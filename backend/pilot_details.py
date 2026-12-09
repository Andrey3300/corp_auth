"""Bounded read-only collection of details for already observed pilot records.

The browser chooses only a catalog key and a previously observed ID, never an
ESI URL, scope, hash or HTTP method. Content is encrypted and follows the same
consent, character lock and deletion rules as the parent data.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections import OrderedDict

from . import sso
from .cache import cache_deadline, single_page_response
from .config import Settings
from .db import Database
from .pilot_catalog import HISTORY_IDENTITIES, PILOT_DETAILS, PILOT_MODULES, PilotDetail
from .pilot_sync import MAX_ITEMS, decrypt_json, encrypt_json

# A version bump schedules a fresh bounded scan when new automatic detail
# types are added. New parent observations are always queued on their own.
BACKFILL_CATALOG_VERSION = 1
BACKFILL_ROWS_PER_CYCLE = 25
BACKFILL_ENCRYPTED_BYTES = 8 * 1024 * 1024

# Required top-level fields in the pinned ESI schema. Fleet membership is
# sensitive and rapidly changing; malformed results must not be cached as a
# valid empty or partial fleet. Nested structures are not fully schema-checked.
_FLEET_FIELDS = {
    'fleet_info': (('motd', str), ('is_free_move', bool), ('is_registered', bool), ('is_voice_enabled', bool)),
    'fleet_members': (('character_id', int), ('ship_type_id', int), ('wing_id', int), ('squad_id', int),
                      ('role', str), ('role_name', str), ('join_time', str), ('takes_fleet_warp', bool),
                      ('solar_system_id', int)),
    'fleet_wings': (('id', int), ('name', str), ('squads', list)),
}


def _record_id(detail: PilotDetail, value) -> str:
    if detail.id_kind == 'uuid':
        if not isinstance(value, str) or len(value) != 36:
            raise ValueError('invalid ID')
        try:
            canonical = str(uuid.UUID(value))
        except (ValueError, AttributeError) as exc:
            raise ValueError('invalid ID') from exc
        if value.lower() != canonical:
            raise ValueError('invalid ID')
        return canonical
    if isinstance(value, bool):
        raise ValueError('invalid ID')
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,18}', value):
        number = int(value)
    else:
        raise ValueError('invalid ID')
    if not 0 < number < 2**63:
        raise ValueError('invalid ID')
    return str(number)


def _eligible(detail: PilotDetail, item) -> bool:
    if not isinstance(item, dict):
        return False
    if not detail.when_field:
        return True
    value = item.get(detail.when_field)
    return value is detail.when_value if isinstance(detail.when_value, bool) else value == detail.when_value


def _parent_items(detail: PilotDetail, data) -> list:
    if detail.array_field:
        data = data.get(detail.array_field) if isinstance(data, dict) else None
    elif isinstance(data, dict) and PILOT_MODULES[detail.module].kind == 'object':
        # Some parents (e.g. the current fleet) are single objects, not lists.
        return [data]
    return data if isinstance(data, list) else []


def enqueue(conn, character_id: int, module: str, data) -> None:
    """Add observed records to the persistent queue, without resetting caches."""
    jobs = set()
    for detail in PILOT_DETAILS.values():
        if detail.module != module or not detail.auto:
            continue
        for item in _parent_items(detail, data):
            if not _eligible(detail, item):
                continue
            try:
                record_id = _record_id(detail, item.get(detail.id_field))
            except ValueError:
                continue
            jobs.add((character_id, detail.key, detail.module, record_id))
    if jobs:
        conn.executemany('''INSERT OR IGNORE INTO pilot_details(character_id,kind,module,record_id)
                            VALUES(?,?,?,?)''', jobs)


def _find_parent(db: Database, settings: Settings, character_id: int,
                 detail: PilotDetail, record_id: str):
    with db.connection() as conn:
        if detail.module in HISTORY_IDENTITIES:
            row = conn.execute('SELECT data_encrypted FROM pilot_history WHERE character_id=? AND module=? AND record_id=?',
                               (character_id, detail.module, record_id)).fetchone()
            # UUIDs are case-insensitive; normal ESI responses are canonical
            # lowercase, but an older archived parent might use uppercase.
            if not row and detail.id_kind == 'uuid':
                row = conn.execute('''SELECT data_encrypted FROM pilot_history
                                      WHERE character_id=? AND module=? AND record_id=? COLLATE NOCASE LIMIT 1''',
                                   (character_id, detail.module, record_id)).fetchone()
        else:
            row = conn.execute('SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module=?',
                               (character_id, detail.module)).fetchone()
    if not row or not row['data_encrypted']:
        return None
    data = decrypt_json(settings, row['data_encrypted'])
    items = [data] if detail.module in HISTORY_IDENTITIES else _parent_items(detail, data)
    for item in items:
        if not _eligible(detail, item):
            continue
        try:
            if _record_id(detail, item.get(detail.id_field)) == record_id:
                return item
        except ValueError:
            continue
    return None


def enqueue_existing(db: Database, settings: Settings, character_id: int) -> None:
    """Queue details for previously saved parents in small, restartable batches.

    This migration covers both record-based archives and older snapshots. It
    never deletes or modifies parent data. A corrupt batch is rolled back and
    postponed; other modules can still make progress. The character lock is
    required, just as for normal collection and deletion.
    """
    modules = sorted({detail.module for detail in PILOT_DETAILS.values() if detail.auto})
    if not modules:
        return
    now = int(time.time())
    with db.connection() as conn:
        if not conn.execute("SELECT 1 FROM pilot_authorizations WHERE character_id=? AND state='ready'", (character_id,)).fetchone():
            return
        conn.executemany('''INSERT OR IGNORE INTO pilot_detail_backfills(character_id,module,catalog_version)
                            VALUES(?,?,?)''', [(character_id, module, BACKFILL_CATALOG_VERSION) for module in modules])
        job = conn.execute('''SELECT module,cursor FROM pilot_detail_backfills
                              WHERE character_id=? AND catalog_version=? AND finished=0 AND next_allowed_at<=?
                              ORDER BY last_turn,module LIMIT 1''', (character_id, BACKFILL_CATALOG_VERSION, now)).fetchone()
    if not job:
        return
    module = job['module']
    try:
        with db.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            turn = conn.execute('''SELECT COALESCE(MAX(last_turn),0)+1 FROM pilot_detail_backfills
                                   WHERE character_id=? AND catalog_version=?''',
                                (character_id, BACKFILL_CATALOG_VERSION)).fetchone()[0]
            cursor = job['cursor']
            finished = True
            if module in HISTORY_IDENTITIES:
                count = size = 0
                rows = conn.execute('''SELECT record_id,data_encrypted FROM pilot_history
                                       WHERE character_id=? AND module=? AND record_id>?
                                       ORDER BY record_id LIMIT ?''',
                                    (character_id, module, cursor, BACKFILL_ROWS_PER_CYCLE + 1))
                for row in rows:
                    if count >= BACKFILL_ROWS_PER_CYCLE or (count and size >= BACKFILL_ENCRYPTED_BYTES):
                        finished = False
                        break
                    data = decrypt_json(settings, row['data_encrypted'])
                    enqueue(conn, character_id, module, [data])
                    cursor = row['record_id']
                    count += 1
                    size += len(row['data_encrypted'])
            else:
                row = conn.execute('''SELECT data_encrypted FROM pilot_snapshots
                                      WHERE character_id=? AND module=?''', (character_id, module)).fetchone()
                if row and row['data_encrypted']:
                    enqueue(conn, character_id, module, decrypt_json(settings, row['data_encrypted']))
            conn.execute('''UPDATE pilot_detail_backfills SET cursor=?,finished=?,last_turn=?,next_allowed_at=0,last_error=NULL
                            WHERE character_id=? AND module=? AND catalog_version=?''',
                         (cursor, int(finished), turn, character_id, module, BACKFILL_CATALOG_VERSION))
    except sso.ExternalError:
        # Never silently discard a corrupted parent or its checkpoint, and do
        # not let it block unrelated modules forever. The message is generic.
        with db.connection() as conn:
            conn.execute('''UPDATE pilot_detail_backfills SET last_turn=(SELECT COALESCE(MAX(last_turn),0)+1
                         FROM pilot_detail_backfills WHERE character_id=? AND catalog_version=?),
                         next_allowed_at=?,last_error=? WHERE character_id=? AND module=? AND catalog_version=?''',
                         (character_id, BACKFILL_CATALOG_VERSION, now + 3600,
                          'Не удалось прочитать сохранённые данные для очереди подробностей.',
                          character_id, module, BACKFILL_CATALOG_VERSION))


def _failure(db: Database, character_id: int, detail: PilotDetail, record_id: str,
             exc: sso.ExternalError) -> None:
    now = int(time.time())
    delay = max(900, exc.retry_after, exc.cache_until - now,
                86400 if exc.status == 404 else 0, detail.ttl if exc.successful_response else 0)
    status = 'forbidden' if exc.status in (401, 403) else 'error'
    # A missing historical item is common once it ages out of ESI. Limit the
    # failed ID for a day, but don't pause unrelated, still available details
    # for 15 minutes. One request/minute still protects the error budget.
    character_delay = min(delay, 60 if exc.status == 404 else 900)
    with sso.snapshot_lock(character_id), db.connection() as conn:
        conn.execute('''UPDATE pilot_details SET status=CASE WHEN status='forbidden' THEN 'forbidden' ELSE ? END,
                        last_attempt_at=?,last_error=?,next_allowed_at=?
                        WHERE character_id=? AND kind=? AND record_id=?''',
                     (status, now, exc.message[:500], now + delay, character_id, detail.key, record_id))
        conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)',
                     (f'pilot_detail_next:{character_id}', str(now + character_delay)))
        if exc.status == 401:
            conn.execute("UPDATE pilot_authorizations SET state='reauthorize' WHERE character_id=?", (character_id,))
        if exc.status == 403:
            conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)',
                         (f'pilot_error_pause:{character_id}', str(now + 300)))
        if exc.status == 429:
            conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                         "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                         (str(now + delay),))


def _authorized_detail(db: Database, settings: Settings, character_id: int, kind: str, raw_id: str):
    """Resolve a known parent with a valid grant, but never initiate ESI."""
    detail = PILOT_DETAILS.get(kind)
    if not detail:
        raise sso.ExternalError('Раздел не найден.', status=404)
    try:
        record_id = _record_id(detail, raw_id)
    except ValueError as exc:
        raise sso.ExternalError('Запись не найдена.', status=404) from exc
    with db.connection() as conn:
        auth = conn.execute('SELECT state,scopes FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
        parent_state = conn.execute('SELECT status,data_encrypted FROM pilot_snapshots WHERE character_id=? AND module=?',
                                    (character_id, detail.module)).fetchone()
        row = conn.execute('SELECT * FROM pilot_details WHERE character_id=? AND kind=? AND record_id=?',
                           (character_id, kind, record_id)).fetchone()
    scopes = set(json.loads(auth['scopes'])) if auth and auth['state'] == 'ready' else set()
    required = {PILOT_MODULES[detail.module].scope}
    if detail.scope:
        required.add(detail.scope)
    if not required.issubset(scopes):
        raise sso.ExternalError('Нет действующего согласия для этих подробностей.', status=403)
    if not parent_state or not parent_state['data_encrypted'] or parent_state['status'] == 'forbidden':
        raise sso.ExternalError('Раздел сейчас недоступен.', status=404)
    parent = _find_parent(db, settings, character_id, detail, record_id)
    if not parent:
        raise sso.ExternalError('Запись не найдена в полученных данных.', status=404)
    return detail, record_id, parent, row


def _detail_result(db: Database, character_id: int, kind: str, record_id: str,
                   items, status: str, last_success, last_error) -> dict:
    with db.connection() as conn:
        count = conn.execute('''SELECT COUNT(*) FROM pilot_detail_versions
                                WHERE character_id=? AND kind=? AND record_id=?''',
                             (character_id, kind, record_id)).fetchone()[0]
    return {'items': items, 'status': status, 'last_success': last_success,
            'last_error': last_error, 'version_count': count}


class DetailRefreshQueue:
    """Small in-memory queue for refreshing details after serving a cache hit."""
    MAX_PENDING = 512

    def __init__(self, db: Database, settings: Settings):
        self.db, self.settings = db, settings
        self._lock = threading.Lock()
        self._pending = OrderedDict()
        self._inflight = set()

    def schedule_if_due(self, character_id: int, kind: str, record_id: str) -> bool:
        now = int(time.time())
        with self.db.connection() as conn:
            row = conn.execute('SELECT next_allowed_at FROM pilot_details WHERE character_id=? AND kind=? AND record_id=?',
                               (character_id, kind, record_id)).fetchone()
            pauses = conn.execute("SELECT value FROM app_metadata WHERE key IN (?,?,?)",
                                  (f'pilot_detail_next:{character_id}', f'pilot_error_pause:{character_id}',
                                   'esi_cooldown_until')).fetchall()
        job = (character_id, kind, record_id)
        with self._lock:
            if job in self._inflight or job in self._pending:
                return True
            if (not row or row['next_allowed_at'] > now or any(int(p['value']) > now for p in pauses)
                    or len(self._pending) >= self.MAX_PENDING):
                return False
            self._pending[job] = None
            return True

    def is_pending(self, character_id: int, kind: str, record_id: str) -> bool:
        with self._lock:
            job = (character_id, kind, record_id)
            return job in self._pending or job in self._inflight

    def clear(self, character_id: int) -> None:
        with self._lock:
            for job in list(self._pending):
                if job[0] == character_id:
                    del self._pending[job]

    def run_once(self) -> bool:
        with self._lock:
            if not self._pending:
                return False
            job, _ = self._pending.popitem(last=False)
            self._inflight.add(job)
        try:
            character_id, kind, record_id = job
            with sso.source_lock(character_id):
                # Revalidates consent, scope, known parent, and all ESI pauses.
                get_detail(self.db, self.settings, character_id, kind, record_id, refresh_cached=True)
        except sso.ExternalError:
            pass  # Failure/cooldown is stored by the collector where applicable.
        finally:
            with self._lock:
                self._inflight.discard(job)
        return True


def cached_detail(db: Database, settings: Settings, character_id: int, kind: str, raw_id: str):
    """Read a known, authorized detail without fetching or changing ESI state.

    Caller holds the snapshot lock and separately checks the viewer's role.
    A known refusal is also returned locally without disclosing old content;
    only a genuinely missing detail falls back to the source-locked path.
    """
    _detail, record_id, _parent, row = _authorized_detail(db, settings, character_id, kind, raw_id)
    if row and row['status'] == 'forbidden':
        return {'items': None, 'status': 'forbidden', 'last_success': row['last_success'],
                'last_error': row['last_error'] or 'ESI отказал в доступе.', 'version_count': 0}
    if not row or not row['data_encrypted']:
        return None
    return _detail_result(db, character_id, kind, record_id, decrypt_json(settings, row['data_encrypted']),
                          row['status'], row['last_success'], row['last_error'])


def get_detail(db: Database, settings: Settings, character_id: int, kind: str,
               raw_id: str, *, refresh_cached: bool = False) -> dict:
    """Return an archived detail or make one bounded ESI request. Lock required.

    The HTTP layer checks category access both before and after calling this.
    Worker calls use the same character lock, consent, scope and upstream pauses.
    """
    detail, record_id, parent, row = _authorized_detail(db, settings, character_id, kind, raw_id)
    scope = detail.scope or PILOT_MODULES[detail.module].scope
    now = int(time.time())
    with db.connection() as conn:
        next_request = conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_detail_next:{character_id}',)).fetchone()
        cooldown = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
        pause = conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_error_pause:{character_id}',)).fetchone()
    if not row:
        with db.connection() as conn:
            conn.execute('INSERT OR IGNORE INTO pilot_details(character_id,kind,module,record_id) VALUES(?,?,?,?)',
                         (character_id, kind, detail.module, record_id))
            row = conn.execute('SELECT * FROM pilot_details WHERE character_id=? AND kind=? AND record_id=?',
                               (character_id, kind, record_id)).fetchone()
    if row['data_encrypted'] and row['status'] != 'forbidden' and not refresh_cached:
        return _detail_result(db, character_id, kind, record_id, decrypt_json(settings, row['data_encrypted']),
                              row['status'], row['last_success'], row['last_error'])
    if (row['next_allowed_at'] > now or (next_request and int(next_request['value']) > now)
            or (cooldown and int(cooldown['value']) > now) or (pause and int(pause['value']) > now)):
        if row['data_encrypted'] and row['status'] != 'forbidden':
            return _detail_result(db, character_id, kind, record_id, decrypt_json(settings, row['data_encrypted']),
                                  row['status'], row['last_success'], row['last_error'])
        # Do not expose version counts while this particular detail is forbidden.
        return {'items': None, 'status': row['status'], 'last_success': row['last_success'],
                'last_error': row['last_error'] or 'Подробности ожидают разрешённого запроса ESI.', 'version_count': 0}
    with db.connection() as conn:
        conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)',
                     (f'pilot_detail_next:{character_id}', str(now + 4)))
    try:
        if detail.public:
            # The hash comes only from the encrypted parent, never the URL/API caller.
            kill_hash = parent.get('killmail_hash')
            if not isinstance(kill_hash, str) or not re.fullmatch(r'[0-9a-fA-F]{40}', kill_hash):
                raise sso.ExternalError('В полученной записи нет корректного идентификатора боя.', status=404)
            path = detail.path.format(id=record_id, hash=kill_hash.lower())
            token = None
        else:
            path = detail.path.format(id=record_id) if detail.path.startswith('/') else (
                f'/characters/{character_id}/' + detail.path.format(id=record_id))
            token = sso.refresh_pilot(settings, db, character_id, scope)
        if detail.asset_lookup:
            result, headers = sso.esi_asset_lookup(settings, character_id, detail.asset_lookup, [int(record_id)], token)
        else:
            result, headers = sso.esi_get(settings, path, token)
        valid = ((detail.result_kind == 'object' and isinstance(result, dict)) or
                 (detail.result_kind == 'list' and isinstance(result, list) and len(result) <= MAX_ITEMS and
                  all(isinstance(item, dict) for item in result)))
        # None of the currently catalogued detail GETs declares a page query in
        # the pinned schema. If CCP unexpectedly advertises more than one page,
        # do not silently save the first page as the complete detail.
        if valid:
            valid = single_page_response(headers, result)
        if valid and kind == 'location_structure':
            # A 2xx with no usable name is not a successful name lookup.
            valid = isinstance(result.get('name'), str) and bool(result['name'].strip()) and len(result['name']) <= 200
        if valid and kind in _FLEET_FIELDS:
            records = result if isinstance(result, list) else [result]
            valid = all(all(type(item.get(field)) is expected for field, expected in _FLEET_FIELDS[kind])
                        for item in records)
            if valid and kind == 'fleet_wings':
                valid = all(len(wing['squads']) <= MAX_ITEMS and all(isinstance(squad, dict) and
                            type(squad.get('id')) is int and isinstance(squad.get('name'), str)
                            for squad in wing['squads']) for wing in records)
        if detail.asset_lookup and valid:
            # A lookup must never attach another item's private data to this ID.
            valid = (len(result) <= 1 and all(isinstance(item, dict) and
                     item.get('item_id') == int(record_id) and not isinstance(item.get('item_id'), bool)
                     for item in result))
        if not valid:
            raise sso.ExternalError('ESI вернул неполные подробности; прежние данные сохранены.',
                                    successful_response=True, cache_until=cache_deadline(headers, time.time()))
        # Never discard a valid old result on an encryption/DB failure; still
        # respect the cache deadline when scheduling the next attempt.
        try:
            encrypted = encrypt_json(settings, result)
            deadline = max(now + detail.ttl, cache_deadline(headers, time.time()))
            with sso.snapshot_lock(character_id), db.connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                current = conn.execute('''SELECT data_encrypted,last_success FROM pilot_details
                                          WHERE character_id=? AND kind=? AND record_id=?''',
                                       (character_id, kind, record_id)).fetchone()
                if not current:
                    raise sso.ExternalError('Подробности больше недоступны.')
                # Archive the last confirmed value only when it actually changes.
                # Decryption failure aborts the transaction instead of destroying
                # the previous value. No content hashes or plaintext are stored.
                if current['data_encrypted'] and decrypt_json(settings, current['data_encrypted']) != result:
                    conn.execute('''INSERT INTO pilot_detail_versions(character_id,kind,record_id,data_encrypted,last_success)
                                    VALUES(?,?,?,?,?)''',
                                 (character_id, kind, record_id, current['data_encrypted'], current['last_success']))
                conn.execute('''UPDATE pilot_details SET data_encrypted=?,status='ok',last_success=?,last_attempt_at=?,
                             last_error=NULL,next_allowed_at=? WHERE character_id=? AND kind=? AND record_id=?''',
                             (encrypted, now, now, deadline, character_id, kind, record_id))
        except Exception as exc:
            raise sso.ExternalError('Не удалось сохранить подробности; прежние данные сохранены.',
                                    cache_until=max(now + detail.ttl, cache_deadline(headers, time.time()))) from exc
        return _detail_result(db, character_id, kind, record_id, result, 'ok', now, None)
    except sso.ExternalError as exc:
        _failure(db, character_id, detail, record_id, exc)
        if row['data_encrypted'] and row['status'] != 'forbidden' and exc.status not in (401, 403):
            return _detail_result(db, character_id, kind, record_id, decrypt_json(settings, row['data_encrypted']),
                                  'error', row['last_success'], exc.message)
        raise


def versions(db: Database, settings: Settings, character_id: int, kind: str,
             raw_id: str, offset: int, limit: int) -> dict:
    """Read older observed detail values without making an ESI request."""
    _detail, record_id, _parent, row = _authorized_detail(db, settings, character_id, kind, raw_id)
    if not row or not row['data_encrypted'] or row['status'] == 'forbidden':
        raise sso.ExternalError('Подробности сейчас недоступны.', status=404)
    result = []
    size = 0
    with db.connection() as conn:
        total = conn.execute('''SELECT COUNT(*) FROM pilot_detail_versions
                                WHERE character_id=? AND kind=? AND record_id=?''',
                             (character_id, kind, record_id)).fetchone()[0]
        rows = conn.execute('''SELECT data_encrypted,last_success FROM pilot_detail_versions
                               WHERE character_id=? AND kind=? AND record_id=?
                               ORDER BY id DESC LIMIT ? OFFSET ?''',
                            (character_id, kind, record_id, limit, offset))
        for version in rows:
            if result and size + len(version['data_encrypted']) > BACKFILL_ENCRYPTED_BYTES:
                break
            result.append({'items': decrypt_json(settings, version['data_encrypted']),
                           'last_success': version['last_success']})
            size += len(version['data_encrypted'])
    next_offset = offset + len(result)
    return {'items': result, 'offset': offset, 'total': total,
            'next_offset': next_offset if next_offset < total else None}


def sync_one(db: Database, settings: Settings, character_id: int) -> None:
    """Refresh at most one known detail per worker cycle. Lock required."""
    now = int(time.time())
    with db.connection() as conn:
        auth = conn.execute('SELECT state,scopes FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
    if not auth or auth['state'] != 'ready':
        return
    scopes = set(json.loads(auth['scopes']))
    automatic = tuple(detail.key for detail in PILOT_DETAILS.values()
                      if detail.auto and PILOT_MODULES[detail.module].scope in scopes
                      and (not detail.scope or detail.scope in scopes))
    if not automatic:
        return
    enqueue_existing(db, settings, character_id)
    placeholders = ','.join('?' for _ in automatic)
    turn_key = f'pilot_detail_turn:{character_id}'
    with db.connection() as conn:
        pauses = conn.execute('SELECT value FROM app_metadata WHERE key IN (?,?,?)',
                              (f'pilot_detail_next:{character_id}', f'pilot_error_pause:{character_id}',
                               'esi_cooldown_until')).fetchall()
        if any(int(pause['value']) > now for pause in pauses):
            return
        previous = conn.execute('SELECT value FROM app_metadata WHERE key=?', (turn_key,)).fetchone()
        turn = int(previous['value']) % 4 if previous else 0
        # Prefer new records for three turns and an already attempted detail on
        # the fourth. An ongoing large backfill must not starve refreshes of
        # changing details, and retries cannot starve never-read records.
        priorities = ('IS NOT NULL', 'IS NULL') if turn == 3 else ('IS NULL', 'IS NOT NULL')
        row = None
        for last_attempt in priorities:
            row = conn.execute(f'''SELECT d.kind,d.record_id FROM pilot_details d
                                  JOIN pilot_snapshots s ON s.character_id=d.character_id AND s.module=d.module
                                  WHERE d.character_id=? AND d.next_allowed_at<=? AND d.kind IN ({placeholders})
                                    AND d.last_attempt_at {last_attempt}
                                    AND s.data_encrypted IS NOT NULL AND s.status IN ('ok','partial','error')
                                  ORDER BY d.last_attempt_at,d.kind,d.record_id LIMIT 1''',
                               (character_id, now, *automatic)).fetchone()
            if row:
                break
        if row:
            conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)', (turn_key, str((turn + 1) % 4)))
    if not row:
        return
    try:
        get_detail(db, settings, character_id, row['kind'], row['record_id'], refresh_cached=True)
    except sso.ExternalError as exc:
        if exc.status == 404:
            # A previously current item can vanish from the upstream snapshot;
            # retain its encrypted detail, but don't loop over it every minute.
            detail = PILOT_DETAILS.get(row['kind'])
            if detail:
                _failure(db, character_id, detail, row['record_id'], exc)
