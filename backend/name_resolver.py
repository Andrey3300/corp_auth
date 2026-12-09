"""Asynchronous, bounded public EVE name resolution for authorized snapshots.

Never accepts browser-provided IDs. IDs come only from an already-authorized
response; the queue exists only in RAM and has no character-to-ID association.
The shared cache hashes IDs and encrypts names with the existing server key.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import threading
import time
from collections import OrderedDict, deque

from cryptography.fernet import Fernet, InvalidToken

from . import sso
from .cache import cache_deadline
from .config import Settings
from .constants import ESI_COMPATIBILITY_DATE
from .db import Database

MAX_DISCOVERED = 2000
MAX_QUEUE = 5000
MAX_PER_RESPONSE = 250
MAX_BATCH = 250
MAX_CACHE = 100_000
NAME_TTL = 7 * 86400
MISSING_TTL = 3600
# A 404 may apply to the whole batch rather than every individual ID. Split
# such batches gradually, with an error-budget-friendly gap between failures.
NOT_FOUND_DELAY = 60

# The public ESI endpoint supports only these categories. Never send instance
# item IDs, mail IDs, contract IDs, player structures, or arbitrary *_id fields.
TYPE = frozenset({'inventory_type'})
PARTY = frozenset({'character', 'corporation', 'alliance', 'faction'})
RECIPIENT_CATEGORIES = {kind: frozenset({kind}) for kind in ('character', 'corporation', 'alliance')}
NAME_FIELDS = {
    'type_id': TYPE, 'skill_id': TYPE, 'ship_type_id': TYPE, 'product_type_id': TYPE,
    'blueprint_type_id': TYPE, 'implant_type_id': TYPE,
    'system_id': frozenset({'solar_system'}), 'solar_system_id': frozenset({'solar_system'}),
    'station_id': frozenset({'station'}), 'region_id': frozenset({'region'}),
    'constellation_id': frozenset({'constellation'}), 'faction_id': frozenset({'faction'}),
    'corporation_id': frozenset({'corporation'}), 'alliance_id': frozenset({'alliance'}),
    'character_id': frozenset({'character'}),
    'client_id': PARTY, 'first_party_id': PARTY, 'second_party_id': PARTY,
    'issuer_id': PARTY, 'assignee_id': PARTY, 'acceptor_id': PARTY,
    'contact_id': PARTY, 'recipient_id': PARTY, 'from': PARTY,
}
CATEGORIES = frozenset().union(*NAME_FIELDS.values())


def _identifier(value):
    if type(value) is int:
        return value if 0 < value < 2**63 else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
        result = int(value)
        return result if 0 < result < 2**63 else None
    return None


def discover_fields(value) -> dict[tuple[str, int], frozenset[str]]:
    """Bound traversal and remember the expected category for each field."""
    result: dict[tuple[str, int], frozenset[str]] = {}
    ids: set[int] = set()
    stack = [value]
    visited = 0
    while stack and len(ids) < MAX_DISCOVERED and visited < 30_000:
        current = stack.pop()
        visited += 1
        if isinstance(current, dict):
            for field, item in current.items():
                categories = NAME_FIELDS.get(field)
                if field == 'location_id':
                    kind = current.get('location_type')
                    categories = {'station': frozenset({'station'}), 'solar_system': frozenset({'solar_system'})}.get(kind) if isinstance(kind, str) else None
                elif field == 'recipient_id':
                    # Mail recipients may be private mailing-list IDs, which
                    # are not public entities supported by universe/names.
                    kind = current.get('recipient_type')
                    categories = RECIPIENT_CATEGORIES.get(kind) if isinstance(kind, str) else None
                if categories:
                    identifier = _identifier(item)
                    if identifier:
                        ids.add(identifier)
                        key = (field, identifier)
                        # If the same field/ID occurs with conflicting explicit
                        # types, no one name is safe for every occurrence.
                        result[key] = result[key] & categories if key in result else categories
                        if len(ids) >= MAX_DISCOVERED:
                            break
                elif field == 'implants' and isinstance(item, list):
                    for raw in item[:MAX_DISCOVERED]:
                        identifier = _identifier(raw)
                        if identifier:
                            ids.add(identifier)
                            result[('implant_type_id', identifier)] = TYPE
                            if len(ids) >= MAX_DISCOVERED:
                                break
                elif isinstance(item, (list, dict)):
                    stack.append(item)
        elif isinstance(current, list):
            # First displayed rows get enqueued first.
            stack.extend(reversed(current[:MAX_DISCOVERED]))
    return result


def discover_ids(value) -> list[int]:
    return list(dict.fromkeys(identifier for _field, identifier in discover_fields(value)))


def name_cache_crypto(token_key: str) -> tuple[Fernet, bytes]:
    """Use the same validated Fernet key material regardless of Base64 padding.

    Recent cryptography versions accept valid Fernet keys without trailing '='
    and with ASCII whitespace, while Python's decoder requires padding. Keep
    existing padded-key HMACs identical and never alter the configured key.
    """
    encoded = token_key.encode()
    cipher = Fernet(encoded)  # Validate first; do not broaden accepted keys.
    compact = b''.join(encoded.split())
    material = base64.urlsafe_b64decode(compact + b'=' * (-len(compact) % 4))
    if len(material) != 32:
        raise ValueError('Invalid Fernet key material')
    return cipher, material


class NameResolver:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self._cipher, self._hash_key = name_cache_crypto(settings.token_key)
        self._lock = threading.Lock()
        self._queue: OrderedDict[int, None] = OrderedDict()
        # Each split stays separate from the rest of the queue, so an invalid
        # ID cannot be immediately recombined with the same valid neighbours.
        self._split_batches: deque[tuple[int, ...]] = deque()
        self._next_attempt = 0
        self._generation = 0
        self._busy = False

    def _id_hash(self, identifier: int) -> str:
        return hmac.new(self._hash_key, b'korpus:public-name:v1:' + str(identifier).encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _remember_pause(conn, deadline: int) -> None:
        # This stores no ID or name. Keep even an error-derived deadline across
        # restarts and shared-cache deletion rather than bypassing ESI pauses.
        conn.execute("INSERT INTO app_metadata(key,value) VALUES('eve_names_next_attempt',?) "
                     "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                     (str(deadline),))

    def _encrypt(self, category: str, name: str | None) -> str:
        return self._cipher.encrypt(json.dumps([category, name], ensure_ascii=False).encode()).decode()

    def _decrypt(self, data: str) -> tuple[str, str | None]:
        try:
            value = json.loads(self._cipher.decrypt(data.encode()).decode())
            if (not isinstance(value, list) or len(value) != 2 or value[0] not in CATEGORIES | {'unknown'} or
                    (value[1] is not None and (not isinstance(value[1], str) or not value[1] or len(value[1]) > 200))):
                raise ValueError('Invalid name cache')
            return value[0], value[1]
        except (InvalidToken, UnicodeError, ValueError, TypeError) as exc:
            raise ValueError('Invalid name cache') from exc

    def for_payload(self, value) -> tuple[dict[str, str], bool]:
        fields = discover_fields(value)
        ids = list(dict.fromkeys(identifier for _field, identifier in fields))
        if not ids:
            return {}, False
        now = int(time.time())
        hashes = {identifier: self._id_hash(identifier) for identifier in ids}
        rows = []
        with self.db.connection() as conn:
            for start in range(0, len(ids), 500):
                part = ids[start:start + 500]
                marks = ','.join('?' for _ in part)
                rows.extend(conn.execute(f'SELECT id_hash,data_encrypted,expires_at FROM eve_public_names WHERE id_hash IN ({marks})',
                                         [hashes[i] for i in part]).fetchall())
        by_hash = {row['id_hash']: row for row in rows}
        cached = {}
        for identifier in ids:
            row = by_hash.get(hashes[identifier])
            if row:
                try:
                    category, name = self._decrypt(row['data_encrypted'])
                    cached[identifier] = (category, name, row['expires_at'])
                except ValueError:
                    pass  # A damaged reference cache must never hide a snapshot.
        names = {f'{field}:{identifier}': cached[identifier][1]
                 for (field, identifier), expected in fields.items()
                 if identifier in cached and cached[identifier][0] in expected and cached[identifier][1]}
        due = [identifier for identifier in ids if identifier not in cached or cached[identifier][2] <= now]
        if due:
            with self._lock:
                for identifier in due[:MAX_PER_RESPONSE]:
                    if len(self._queue) >= MAX_QUEUE and identifier not in self._queue:
                        break
                    self._queue.setdefault(identifier, None)
        return names, bool(due)

    def clear(self) -> None:
        """On personal removal discard all shared references and queued work.

        Entries intentionally have no per-pilot association, so clearing all is
        safer than retaining a potentially sensitive derived lookup. Incrementing
        the generation prevents an already-running request from reintroducing it.
        """
        with self._lock:
            self._generation += 1
            self._queue.clear()
            self._split_batches.clear()
            with self.db.connection() as conn:
                conn.execute('DELETE FROM eve_public_names')

    def run_once(self) -> bool:
        """Resolve one fixed-size batch; failures never block a page read."""
        now = int(time.time())
        with self._lock:
            if self._busy or now < self._next_attempt or not self._queue:
                return False
            self._busy = True
            generation = self._generation
            ids = list(self._split_batches[0]) if self._split_batches else list(self._queue)[:MAX_BATCH]
        try:
            return self._resolve(ids, now, generation)
        finally:
            with self._lock:
                self._busy = False

    def _resolve(self, ids: list[int], now: int, generation: int) -> bool:
        with self.db.connection() as conn:
            row = conn.execute("SELECT MAX(CAST(value AS INTEGER)) AS until FROM app_metadata "
                               "WHERE key IN ('esi_cooldown_until','eve_names_next_attempt')").fetchone()
            if row and row['until'] and row['until'] > now:
                with self._lock:
                    self._next_attempt = max(self._next_attempt, row['until'])
                return False
        headers = {'User-Agent': self.settings.user_agent, 'X-Compatibility-Date': ESI_COMPATIBILITY_DATE,
                   'Accept': 'application/json', 'Accept-Language': 'ru'}
        not_found_delay = 0
        try:
            result, response_headers = sso.request_json('POST', sso.ESI_BASE + '/universe/names',
                                                        headers=headers, json_body=ids)
            if not isinstance(result, list) or len(result) > len(ids):
                raise sso.ExternalError('ESI вернул некорректный список названий.',
                                        cache_until=cache_deadline(response_headers), successful_response=True)
            requested, names = set(ids), {}
            for item in result:
                if (not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] not in requested or
                        item['id'] in names or not isinstance(item.get('category'), str) or item['category'] not in CATEGORIES or
                        not isinstance(item.get('name'), str) or not item['name'] or len(item['name']) > 200):
                    raise sso.ExternalError('ESI вернул некорректное название.',
                                            cache_until=cache_deadline(response_headers), successful_response=True)
                names[item['id']] = (item['category'], item['name'])
            now = math.ceil(time.time())
            deadline = max(now + NAME_TTL, cache_deadline(response_headers, time.time()))
            negative_until = max(now + MISSING_TTL, cache_deadline(response_headers, time.time()))
        except sso.ExternalError as exc:
            now = math.ceil(time.time())
            if exc.http_status == 404 and len(ids) > 1:
                # A batch-level 404 does not prove that every ID is unknown.
                # Test smaller distinct batches later instead of poisoning the
                # negative cache for otherwise valid names. Respect the cached
                # response deadline and spread 404s to protect the ESI budget.
                with self._lock:
                    self._next_attempt = max(self._next_attempt, now + NOT_FOUND_DELAY,
                                             now + exc.retry_after, exc.cache_until)
                    with self.db.connection() as conn:
                        self._remember_pause(conn, self._next_attempt)
                    if generation != self._generation:
                        return False
                    if self._split_batches and self._split_batches[0] == tuple(ids):
                        self._split_batches.popleft()
                    middle = len(ids) // 2
                    self._split_batches.appendleft(tuple(ids[middle:]))
                    self._split_batches.appendleft(tuple(ids[:middle]))
                return True
            if exc.http_status == 404:
                not_found_delay = max(NOT_FOUND_DELAY, exc.retry_after)
                names, deadline = {}, max(now + MISSING_TTL, exc.cache_until)
                negative_until = deadline
            else:
                delay = max(900, exc.retry_after, exc.cache_until - now)
                with self.db.connection() as conn:
                    if exc.status == 429:
                        conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                                     "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                                     (str(now + delay),))
                    self._remember_pause(conn, now + delay)
                with self._lock:
                    self._next_attempt = max(self._next_attempt, now + delay)
                return False
        with self._lock:
            # A deletion may have finished while ESI was answering. Drop the
            # result instead of recreating metadata derived from deleted data.
            if generation != self._generation:
                self._next_attempt = max(self._next_attempt, math.ceil(time.time()) + max(5, not_found_delay))
                with self.db.connection() as conn:
                    self._remember_pause(conn, self._next_attempt)
                return False
            with self.db.connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                for identifier in ids:
                    id_hash = self._id_hash(identifier)
                    category, name = names.get(identifier, ('unknown', None))
                    if name is None:
                        old = conn.execute('SELECT data_encrypted FROM eve_public_names WHERE id_hash=?', (id_hash,)).fetchone()
                        if old:
                            try:
                                category, name = self._decrypt(old['data_encrypted'])
                            except ValueError:
                                pass
                    expires = deadline if identifier in names else negative_until
                    conn.execute('''INSERT INTO eve_public_names(id_hash,data_encrypted,expires_at) VALUES(?,?,?)
                                    ON CONFLICT(id_hash) DO UPDATE SET data_encrypted=excluded.data_encrypted,
                                    expires_at=excluded.expires_at''', (id_hash, self._encrypt(category, name), expires))
                count = conn.execute('SELECT COUNT(*) FROM eve_public_names').fetchone()[0]
                if count > MAX_CACHE:
                    conn.execute('DELETE FROM eve_public_names WHERE id_hash IN (SELECT id_hash FROM eve_public_names ORDER BY expires_at,id_hash LIMIT ?)',
                                 (count - MAX_CACHE,))
                self._next_attempt = max(self._next_attempt, math.ceil(time.time()) + max(5, not_found_delay))
                self._remember_pause(conn, self._next_attempt)
            if self._split_batches and self._split_batches[0] == tuple(ids):
                self._split_batches.popleft()
            for identifier in ids:
                self._queue.pop(identifier, None)
        return True
