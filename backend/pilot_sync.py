"""Read-only, bounded ESI collection and encrypted character data storage.

Only catalogued paths and scopes are used. History is append/update-only: ESI's
rolling windows are not a full account history, so observed rows must not be
removed when they age out upstream. Collection resumes in small batches.
"""
from __future__ import annotations

import json
import math
import time
from html.parser import HTMLParser

from cryptography.fernet import Fernet, InvalidToken

from .cache import cache_deadline, single_page_response
from .chronology import chronological_key
from .config import Settings
from .db import Database, dump
from .pilot_catalog import (HISTORY_DATES, HISTORY_IDENTITIES, MEMBERSHIP_TRUST_SECONDS,
                            OBJECT_REQUIRED_FIELDS, PILOT_MODULES, PilotModule)
from . import sso
from .sync import _page_cache_deadline

MAX_PAGES = 50                 # maximum pages for a current inventory snapshot
HISTORY_PAGES_PER_CYCLE = 5    # one fresh page + bounded older pages per cycle
MAX_CURSOR_PAGES = 5
MAX_ITEMS = 50000
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_MAIL_BODY = 100000
MAX_MODULES_PER_CYCLE = 3
MAX_GAPS = 512
MAX_COLLECTION_SECONDS = 60  # bound lock occupancy; one HTTP request can finish later


class _CursorRecords(list):
    """Plain records plus the boundary between forward and older pages.

    Initial/after pages are fetched first in chronological order. Before pages
    follow in reverse order, so they must never overwrite a record already
    stored in this batch or in the archive. The cursor tokens stay opaque.
    """
    def __init__(self):
        super().__init__()
        self.before_start = None

    def add_forward(self, records):
        if self.before_start is not None:
            raise ValueError('forward page after before page')
        self.extend(records)

    def add_before(self, records):
        if self.before_start is None:
            self.before_start = len(self)
        self.extend(records)

    def is_before(self, index: int) -> bool:
        return self.before_start is not None and index >= self.before_start


def encrypt_json(settings: Settings, value) -> str:
    text = dump(value).encode('utf-8')
    if len(text) > MAX_JSON_BYTES:
        raise sso.ExternalError('Ответ слишком велик для сохранения; предыдущие данные сохранены.')
    return Fernet(settings.token_key.encode()).encrypt(text).decode('ascii')


def decrypt_json(settings: Settings, value: str):
    try:
        return json.loads(Fernet(settings.token_key.encode()).decrypt(value.encode('ascii')))
    except (InvalidToken, ValueError, TypeError, UnicodeError) as exc:
        raise sso.ExternalError('Не удалось прочитать сохранённые личные данные.') from exc


def _identifier(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**63:
        raise sso.ExternalError('ESI вернул некорректный идентификатор; прежние данные сохранены.')
    return value


def _cursor(value):
    # ESI's cursors are opaque. Forward them unchanged, but bound their size.
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise sso.ExternalError('ESI вернул некорректный указатель страниц.')
    return value


def _header(headers, name):
    return next((v for k, v in headers.items() if str(k).lower() == name.lower()), None)


def _history_identity(module: PilotModule, item: dict) -> str:
    if not isinstance(item, dict):
        raise sso.ExternalError('ESI вернул неполную запись; прежние данные сохранены.')
    parts = []
    for name in HISTORY_IDENTITIES[module.key]:
        value = item.get(name)
        if name == 'date' and module.key == 'mining':
            if not isinstance(value, str) or len(value) != 10:
                raise sso.ExternalError('ESI вернул некорректную дату добычи.')
            parts.append(value)
        elif module.kind == 'cursor':
            if not isinstance(value, str) or not value or len(value) > 128:
                raise sso.ExternalError('ESI вернул некорректный идентификатор истории.')
            parts.append(value)
        else:
            parts.append(str(_identifier(value)))
    return ':'.join(parts)


def _sort_key(module: PilotModule, item: dict) -> str:
    for field in HISTORY_DATES.get(module.key, ('date',)):
        value = item.get(field)
        if isinstance(value, str) and value:
            return chronological_key(value)
    value = item.get(module.identity)
    return f'{value:020d}' if isinstance(value, int) and not isinstance(value, bool) and value > 0 else ''


def collect(settings: Settings, character_id: int, module: PilotModule, token: str, progress=None):
    """Return data, complete, warning, cache deadline, next backfill state.

    `complete` is about the current scan, not a promise of complete game
    history. Query limits and retention windows are imposed by ESI itself.
    """
    path = f'/characters/{int(character_id)}/{module.path}'
    cache_until = 0
    had_response = False
    started_at = time.monotonic()
    progress = dict(progress) if isinstance(progress, dict) else {}
    archive = module.key in HISTORY_IDENTITIES

    def request(params=None):
        nonlocal cache_until, had_response
        if time.monotonic() - started_at >= MAX_COLLECTION_SECONDS:
            raise sso.ExternalError('Загрузка заняла слишком много времени; прежние данные сохранены.', retry_after=60)
        data, headers = sso.esi_get(settings, path, token, params)
        had_response = True
        cache_until = max(cache_until, cache_deadline(headers, time.time()))
        # Cursor feeds use their own tokens, not X-Pages. An unexpected page
        # count must not be mistaken for a fully consumed cursor response.
        if module.kind != 'pages' and not single_page_response(headers, data):
            raise sso.ExternalError('ESI вернул неожиданное число страниц; прежние данные сохранены.')
        return data, headers

    try:
        complete, warning, next_progress = True, '', None
        if module.kind == 'pages':
            first, headers = request({'page': 1})
            if not isinstance(first, list):
                raise sso.ExternalError('ESI вернул неполный список; прежние данные сохранены.')
            if len(first) > MAX_ITEMS:
                raise sso.ExternalError('Ответ ESI слишком велик; предыдущие данные сохранены.')
            try:
                pages = int(_header(headers, 'X-Pages'))
            except (ValueError, TypeError) as exc:
                raise sso.ExternalError('ESI не подтвердил число страниц; прежние данные сохранены.') from exc
            if pages == 0 and not first:
                return [], True, '', cache_until, None
            if not 1 <= pages <= 100000:
                raise sso.ExternalError('ESI вернул некорректное число страниц.')
            deadline = _page_cache_deadline(headers)
            modified = _header(headers, 'Last-Modified')
            if archive:
                start = progress.get('page', 2)
                if isinstance(start, bool) or not isinstance(start, int) or start < 2 or start > pages:
                    start = 2
                end = min(pages, start + HISTORY_PAGES_PER_CYCLE - 2)
            else:
                start, end = 2, min(pages, MAX_PAGES)
            requested = max(1, end - start + 2)
            if pages > 1 and deadline is not None and deadline <= time.time() + min(30, 2 + 2 * requested):
                raise sso.ExternalError('Кеш ESI скоро обновится; повторим позднее.', retry_after=60)
            data = list(first)
            for page in range(start, end + 1):
                part, page_headers = request({'page': page})
                if not isinstance(part, list) or str(_header(page_headers, 'X-Pages')) != str(pages):
                    raise sso.ExternalError('Число страниц ESI изменилось; прежние данные сохранены.')
                page_modified = _header(page_headers, 'Last-Modified')
                if modified and page_modified and page_modified != modified:
                    raise sso.ExternalError('Страницы ESI относятся к разным снимкам; прежние данные сохранены.', retry_after=60)
                next_deadline = _page_cache_deadline(page_headers)
                if next_deadline is not None:
                    deadline = min(deadline, next_deadline) if deadline is not None else next_deadline
                if deadline is not None and deadline <= time.time():
                    raise sso.ExternalError('Кеш ESI изменился во время загрузки; прежние данные сохранены.', retry_after=60)
                data.extend(part)
                if len(data) > MAX_ITEMS:
                    raise sso.ExternalError('Ответ ESI слишком велик; предыдущие данные сохранены.')
            if end < pages:
                complete = False
                warning = ('Старые страницы ESI загружаются постепенно; история пока неполная.' if archive
                           else 'Показана ограниченная выборка; не все страницы ESI загружены.')
                next_progress = {'page': end + 1} if archive else None
            # A completed scan will begin again at page 1/2 next cycle. New
            # records may shift page numbers while a long backfill is running.
        elif module.kind in ('mail', 'transactions'):
            data = []
            state = dict(progress)
            high = state.get('high')
            if high is not None:
                high = _identifier(high)
            backfill = state.get('backfill')
            if backfill is not None:
                backfill = _identifier(backfill)
            done = bool(state.get('done', False))
            gaps = state.get('gaps', [])
            if not isinstance(gaps, list) or len(gaps) > MAX_GAPS:
                raise sso.ExternalError('Не удалось продолжить загрузку истории.')
            for gap in gaps:
                if not isinstance(gap, list) or len(gap) != 2:
                    raise sso.ExternalError('Не удалось продолжить загрузку истории.')
                _identifier(gap[0]); _identifier(gap[1])

            def batch(cursor=None):
                key = 'last_mail_id' if module.kind == 'mail' else 'from_id'
                part, _headers = request({key: cursor} if cursor is not None else None)
                if not isinstance(part, list) or not all(isinstance(item, dict) for item in part):
                    raise sso.ExternalError('ESI вернул неполный список; прежние данные сохранены.')
                ids = [_identifier(item.get(module.identity)) for item in part]
                if len(set(ids)) != len(ids):
                    raise sso.ExternalError('Непоследовательные страницы ESI; прежние данные сохранены.', retry_after=60)
                if cursor is not None:
                    if module.kind == 'transactions' and ids and ids[0] == cursor:
                        # Official from-id pagination includes the requested row.
                        # Strip the overlap; a single row signals end of history.
                        ids, part = ids[1:], part[1:]
                    if cursor in ids or (module.kind == 'mail' and any(i >= cursor for i in ids)):
                        raise sso.ExternalError('Указатель ESI не изменился; прежние данные сохранены.', retry_after=60)
                return part, ids

            first, ids = batch()
            data.extend(first)
            overflow = False
            if high and ids and high not in ids:
                # No overlap with the previously seen head: bridge this gap
                # separately from the original backward scan. IDs are opaque
                # for ordering; stop only when the old record is encountered.
                if len(gaps) < MAX_GAPS:
                    gaps.append([ids[-1], high])
                else:
                    overflow = True
                    warning = 'Новые записи загружаются постепенно; возможна задержка.'
            if ids and not overflow:
                high = ids[0]
            # An initially empty mailbox/transaction feed may later gain more
            # than one page. Treat its first nonempty result as a new initial
            # scan, rather than retaining the prior "done" checkpoint forever.
            if not progress or (state.get('high') is None and ids and backfill is None):
                backfill = ids[-1] if ids else None
                done = not ids or (module.kind == 'mail' and len(ids) < 50)
            for _ in range(MAX_CURSOR_PAGES - 1):
                if gaps:
                    cursor, target = gaps[0]
                    part, older_ids = batch(cursor)
                    data.extend(part)
                    if not older_ids or target in older_ids or (module.kind == 'mail' and len(older_ids) < 50):
                        gaps.pop(0)
                    else:
                        gaps[0][0] = older_ids[-1]
                elif not done and backfill:
                    part, older_ids = batch(backfill)
                    data.extend(part)
                    if not older_ids or (module.kind == 'mail' and len(older_ids) < 50):
                        done = True
                    if older_ids:
                        backfill = older_ids[-1]
                else:
                    break
                if len(data) > MAX_ITEMS:
                    raise sso.ExternalError('Ответ ESI слишком велик; предыдущие данные сохранены.')
            complete = done and not gaps and not warning
            if not complete and not warning:
                warning = 'История постепенно загружается в глубину; доступность старых записей зависит от ESI.'
            next_progress = {'high': high, 'backfill': backfill, 'done': done, 'gaps': gaps}
        elif module.kind == 'calendar':
            # Calendar uses a chronological event ID, not X-Pages or a wallet
            # from_id. ESI starts from upcoming events; it cannot reconstruct
            # events that disappeared before the character was connected.
            data = []
            cursor = progress.get('from_event')
            if cursor is not None:
                cursor = _identifier(cursor)
            first, _headers = request()
            if not isinstance(first, list):
                raise sso.ExternalError('ESI вернул неполный календарь; прежние данные сохранены.')
            ids = [_identifier(item.get('event_id')) for item in first if isinstance(item, dict)]
            if len(ids) != len(first) or len(set(ids)) != len(ids):
                raise sso.ExternalError('ESI вернул некорректный календарь.')
            data.extend(first)
            if cursor is None and len(first) >= 50:
                cursor = ids[-1]
            elif cursor is None:
                complete = True
            for _ in range(MAX_CURSOR_PAGES - 1):
                if cursor is None:
                    break
                part, _headers = request({'from_event': cursor})
                if not isinstance(part, list):
                    raise sso.ExternalError('ESI вернул неполный календарь; прежние данные сохранены.')
                older = [_identifier(item.get('event_id')) for item in part if isinstance(item, dict)]
                if len(older) != len(part) or len(set(older)) != len(older):
                    raise sso.ExternalError('ESI вернул некорректный календарь.')
                raw_count = len(part)
                if older and older[0] == cursor:
                    part, older = part[1:], older[1:]
                if cursor in older:
                    raise sso.ExternalError('Указатель календаря ESI не изменился.')
                data.extend(part)
                if not older or raw_count < 50:
                    cursor = None
                    break
                cursor = older[-1]
            complete = cursor is None
            if not complete:
                warning = 'Доступные события календаря загружаются постепенно.'
                next_progress = {'from_event': cursor}
        elif module.kind == 'cursor':
            # Newer ESI routes use opaque tokens, not from_id. Keep both the
            # forward monitoring token and the older/backfill token verbatim.
            field = 'objectives' if module.key == 'campaigns' else 'listings'
            data = _CursorRecords()
            after = _cursor(progress.get('after'))
            before = _cursor(progress.get('before'))
            started = bool(progress.get('started'))
            done = bool(progress.get('done'))

            def cursor_batch(direction=None, token_value=None):
                params = {'limit': 100}
                if direction and token_value:
                    params[direction] = token_value
                result, _headers = request(params)
                if not isinstance(result, dict) or not isinstance(result.get(field), list):
                    raise sso.ExternalError('ESI вернул неполный список; прежние данные сохранены.')
                cursor_info = result.get('cursor') or {}
                if not isinstance(cursor_info, dict):
                    raise sso.ExternalError('ESI вернул некорректный указатель страниц.')
                return result[field], _cursor(cursor_info.get('before')), _cursor(cursor_info.get('after'))

            # If the initial listing was empty there is no forward token yet.
            # Treat a later nonempty response as a fresh initial scan; otherwise
            # older entries beyond its first page would be skipped forever.
            initial = not started or after is None
            first, first_before, first_after = cursor_batch('after' if not initial else None, after)
            data.add_forward(first)
            if initial:
                before, done = first_before, not first
                started = bool(first)
            if first:
                if not first_after:
                    raise sso.ExternalError('ESI не подтвердил указатель новых записей; прежние данные сохранены.')
                if after == first_after:
                    raise sso.ExternalError('Указатель ESI не изменился; прежние данные сохранены.')
                after = first_after
            forward_pending = bool(first and progress.get('after'))
            budget = MAX_CURSOR_PAGES - 1
            # Reserve at least two requests for older pages while catching up.
            for _ in range(min(2, budget) if forward_pending else 0):
                part, _old, newer = cursor_batch('after', after)
                budget -= 1
                data.add_forward(part)
                if not part:
                    forward_pending = False
                    break
                if not newer or newer == after:
                    raise sso.ExternalError('Указатель ESI не изменился; прежние данные сохранены.')
                after = newer
            while budget > 0 and not done and before:
                part, older, _new = cursor_batch('before', before)
                budget -= 1
                data.add_before(part)
                if not part:
                    done = True
                    break
                if not older or older == before:
                    raise sso.ExternalError('Указатель ESI не изменился; прежние данные сохранены.')
                before = older
            if not done and not before:
                warning = 'ESI не подтвердил возможность загрузить более старые страницы.'
            complete = done and not forward_pending and not warning
            if not complete and not warning:
                warning = 'Доступные страницы истории ESI загружаются постепенно.'
            next_progress = {'started': started, 'after': after, 'before': before, 'done': done}
        else:
            params = {'include_completed': 'true'} if module.key == 'industry' else None
            data, headers = request(params)
            valid = ((module.kind == 'list' and isinstance(data, list)) or
                     (module.kind == 'object' and isinstance(data, dict)) or
                     (module.kind == 'scalar' and isinstance(data, (int, float)) and not isinstance(data, bool) and math.isfinite(data)))
            if valid and module.kind == 'object':
                # A malformed 2xx must not replace the previous snapshot with
                # a missing array or another incomplete top-level object.
                # Exact types also prevent booleans being accepted as integers.
                valid = all(type(data.get(field)) is kind for field, kind in
                            OBJECT_REQUIRED_FIELDS.get(module.key, {}).items())
            if not valid:
                raise sso.ExternalError('ESI вернул неожиданный формат; прежние данные сохранены.')
            if isinstance(data, list) and len(data) > MAX_ITEMS:
                data = data[:MAX_ITEMS]
                complete = False
                warning = 'Показана ограниченная выборка записей.'
        if isinstance(data, list) and module.identity and not archive:
            if not all(isinstance(item, dict) for item in data):
                raise sso.ExternalError('ESI вернул неполные записи; прежние данные сохранены.')
            ids = [_identifier(item.get(module.identity)) for item in data]
            if len(set(ids)) != len(ids):
                raise sso.ExternalError('Страницы ESI перекрываются; прежние данные сохранены.', retry_after=60)
        if archive:
            # Validate identifiers before committing any part of an archive.
            identities = [_history_identity(module, item) for item in data]
            if module.kind == 'pages' and len(set(identities)) != len(identities):
                raise sso.ExternalError('Страницы ESI перекрываются; прежние данные сохранены.', retry_after=60)
        return data, complete, warning, cache_until, next_progress
    except sso.ExternalError as exc:
        if had_response or exc.successful_response:
            exc.cache_until = max(exc.cache_until, cache_until, math.ceil(time.time()) + module.ttl)
        raise
    except Exception as exc:
        deadline = max(cache_until, math.ceil(time.time()) + module.ttl) if had_response else 0
        raise sso.ExternalError('Не удалось обработать ответ ESI; прежние данные сохранены.', cache_until=deadline) from exc


def _set_error(db: Database, character_id: int, module: PilotModule, exc: sso.ExternalError):
    now = int(time.time())
    delay = max(900, exc.retry_after, exc.cache_until - now)
    status = 'forbidden' if exc.status in (401, 403) else 'error'
    with sso.snapshot_lock(character_id), db.connection() as conn:
        conn.execute('''INSERT INTO pilot_snapshots(character_id,module,status,last_attempt_at,last_error,last_error_at,next_allowed_at)
                     VALUES(?,?,?,?,?,?,?) ON CONFLICT(character_id,module) DO UPDATE SET
                     status=CASE WHEN pilot_snapshots.status='forbidden' THEN 'forbidden' ELSE excluded.status END,
                     last_attempt_at=excluded.last_attempt_at,last_error=excluded.last_error,
                     last_error_at=excluded.last_error_at,next_allowed_at=excluded.next_allowed_at''',
                     (character_id, module.key, status, now, exc.message[:500], now, now + delay))
        if exc.status == 401:
            conn.execute("UPDATE pilot_authorizations SET state='reauthorize' WHERE character_id=?", (character_id,))
        if exc.status == 403:
            # A denied scope must not trigger dozens of other requests in a
            # minute while the shared ESI error budget is being exhausted.
            conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)',
                         (f'pilot_error_pause:{character_id}', str(now + 300)))
        if exc.status == 429:
            conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                         "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                         (str(now + delay),))


def verified_corporation(db: Database, settings: Settings, character_id: int) -> tuple[int, int]:
    """Return the last verified affiliation and its original check time.

    A cached CCP response must never be relabelled as a new check. Fail closed
    after the trust interval and never query again before the upstream cache or
    an error cooldown allows it. Caller holds the character lock.
    """
    now = int(time.time())
    key = f'pilot_corp_retry:{character_id}'
    with db.connection() as conn:
        row = conn.execute('SELECT verified_corporation_id,corporation_checked_at FROM pilot_authorizations WHERE character_id=?',
                           (character_id,)).fetchone()
        retry = conn.execute('SELECT value FROM app_metadata WHERE key=?', (key,)).fetchone()
        cooldown = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
        next_at = int(retry['value']) if retry else 0
        checked = row['corporation_checked_at'] if row else None
        if (row and row['verified_corporation_id'] and checked and now - MEMBERSHIP_TRUST_SECONDS <= checked <= now + 60
                and next_at > now):
            return row['verified_corporation_id'], checked
        if next_at > now:
            raise sso.ExternalError('Подтверждение корпорации временно недоступно.', retry_after=next_at - now)
        if cooldown and int(cooldown['value']) > now:
            raise sso.ExternalError('ESI временно ограничил запросы.', status=429, retry_after=int(cooldown['value']) - now)
        # Reserve an error cooldown before the network call, including a crash.
        conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)', (key, str(now + 900)))
    try:
        corp, next_at = sso.character_affiliation(settings, character_id)
    except sso.ExternalError as exc:
        next_at = max(now + 900, now + exc.retry_after, exc.cache_until,
                      now + 3600 if exc.successful_response else 0)
        with db.connection() as conn:
            conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)', (key, str(next_at)))
            if exc.status == 429:
                conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                             "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                             (str(now + max(900, exc.retry_after)),))
        raise
    with sso.snapshot_lock(character_id), db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        # Persist verification together with its cache deadline. If a later
        # callback transaction fails, stale membership must not remain trusted.
        conn.execute('UPDATE pilot_authorizations SET verified_corporation_id=?,corporation_checked_at=? WHERE character_id=?',
                     (corp, now, character_id))
        conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)', (key, str(max(now + 3600, next_at))))
    return corp, now


def corporation_profile(db: Database, settings: Settings, corp_id: int, *, allow_network: bool = True) -> dict:
    """Find a public corp name without adding an unrelated corp to the group."""
    placeholder = f'Корпорация #{corp_id}'
    with db.connection() as conn:
        group = conn.execute('SELECT name,ticker FROM corporations WHERE id=?', (corp_id,)).fetchone()
        if group:
            return {'corporation_id': corp_id, 'corporation_name': group['name'], 'ticker': group['ticker']}
        char = conn.execute('SELECT corporation_name FROM characters WHERE corporation_id=? AND corporation_name IS NOT NULL AND corporation_name<>? LIMIT 1',
                            (corp_id, placeholder)).fetchone()
    if char:
        return {'corporation_id': corp_id, 'corporation_name': char['corporation_name'], 'ticker': ''}
    if allow_network:
        try:
            data, _ = sso.esi_get(settings, f'/corporations/{corp_id}')
            if isinstance(data, dict) and isinstance(data.get('name'), str) and data['name']:
                return {'corporation_id': corp_id, 'corporation_name': data['name'][:200],
                        'ticker': str(data.get('ticker') or '')[:20]}
        except sso.ExternalError as exc:
            if exc.status == 429:
                with db.connection() as conn:
                    conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                                 "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                                 (str(int(time.time()) + max(900, exc.retry_after)),))
    return {'corporation_id': corp_id, 'corporation_name': placeholder, 'ticker': ''}


def _refresh_corporation(db: Database, settings: Settings, character_id: int):
    """Refresh affiliation on the CCP cache schedule; failure never extends trust."""
    with db.connection() as conn:
        row = conn.execute('SELECT corporation_checked_at FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
    if not row:
        return
    try:
        corp, checked = verified_corporation(db, settings, character_id)
    except sso.ExternalError:
        return
    profile = corporation_profile(db, settings, corp, allow_network=False)
    with sso.snapshot_lock(character_id), db.connection() as conn:
        conn.execute('UPDATE characters SET corporation_id=?,corporation_name=? WHERE id=?',
                     (corp, profile['corporation_name'], character_id))
        conn.execute('UPDATE pilot_authorizations SET verified_corporation_id=?,corporation_checked_at=? WHERE character_id=?',
                     (corp, checked, character_id))

def migrate_legacy_history(db: Database, settings: Settings, character_id: int, module: PilotModule):
    """Move early encrypted list snapshots into the per-record archive once.

    Older experimental builds stored historical entries only in a snapshot.
    Keep existing archive entries on conflict and clear the old list only in
    the same transaction. Corrupt or unrecognized data is never discarded.
    Callers serialize this with the snapshot lock.
    """
    if module.key not in HISTORY_IDENTITIES:
        return
    with db.connection() as conn:
        row = conn.execute('SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module=?',
                           (character_id, module.key)).fetchone()
    if not row or not row['data_encrypted']:
        return
    original = row['data_encrypted']
    data = decrypt_json(settings, original)
    if not isinstance(data, list):
        raise sso.ExternalError('Не удалось перенести прежний снимок истории; данные сохранены.')
    if not data:
        return
    records = {}
    for item in data:
        key = _history_identity(module, item)
        records.setdefault(key, (_sort_key(module, item), encrypt_json(settings, item)))
    empty = encrypt_json(settings, [])
    now = int(time.time())
    with db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        current = conn.execute('SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module=?',
                               (character_id, module.key)).fetchone()
        if not current or current['data_encrypted'] != original:
            raise sso.ExternalError('Снимок истории изменился во время переноса; повторите позже.')
        conn.executemany('''INSERT OR IGNORE INTO pilot_history(character_id,module,record_id,sort_key,data_encrypted,observed_at)
                            VALUES(?,?,?,?,?,?)''',
                         [(character_id, module.key, key, sort_key, encrypted, now)
                          for key, (sort_key, encrypted) in records.items()])
        from .pilot_details import enqueue
        enqueue(conn, character_id, module.key, data)
        conn.execute('UPDATE pilot_snapshots SET data_encrypted=? WHERE character_id=? AND module=?',
                     (empty, character_id, module.key))


def _save_snapshot(db: Database, settings: Settings, character_id: int, module: PilotModule,
                   data, complete: bool, warning: str, cache_until: int, progress, attempt: int):
    if module.key in HISTORY_IDENTITIES:
        with sso.snapshot_lock(character_id):
            migrate_legacy_history(db, settings, character_id, module)
    now = int(time.time())
    # Encrypt outside SQLite, then commit all rows and the checkpoint atomically.
    # Repeating a batch after a crash is safe because records have stable IDs.
    encrypted_progress = encrypt_json(settings, progress) if progress is not None else None
    if module.key in HISTORY_IDENTITIES:
        encrypted_data = encrypt_json(settings, [])
        records = {}
        for index, item in enumerate(data):
            key = _history_identity(module, item)
            # For cursor pages ESI defines precedence by direction, not by a
            # string comparison of timestamps. Later `after` observations win;
            # `before` observations never replace anything already seen. A
            # plain list here represents a fresh/current observation (e.g. a
            # caller saving a snapshot directly), not an older page.
            before = (module.kind == 'cursor' and isinstance(data, _CursorRecords)
                      and data.is_before(index))
            if key not in records or (module.kind == 'cursor' and not before):
                records[key] = (_sort_key(module, item), encrypt_json(settings, item), before)
    else:
        encrypted_data = encrypt_json(settings, data)
        records = {}
    with sso.snapshot_lock(character_id), db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        for record_id, (sort_key, encrypted, before) in records.items():
            sql = '''INSERT INTO pilot_history(character_id,module,record_id,sort_key,data_encrypted,observed_at)
                     VALUES(?,?,?,?,?,?) ON CONFLICT(character_id,module,record_id)'''
            if before:
                sql += ' DO NOTHING'
            else:
                sql += ''' DO UPDATE SET sort_key=excluded.sort_key,data_encrypted=excluded.data_encrypted,
                           observed_at=excluded.observed_at'''
            conn.execute(sql, (character_id, module.key, record_id, sort_key, encrypted, now))
        from .pilot_details import enqueue
        enqueue(conn, character_id, module.key, data)
        conn.execute('''INSERT INTO pilot_snapshots(character_id,module,status,data_encrypted,complete,last_success,last_attempt_at,last_error,last_error_at,next_allowed_at,backfill_state)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(character_id,module) DO UPDATE SET
                     status=excluded.status,data_encrypted=excluded.data_encrypted,complete=excluded.complete,
                     last_success=excluded.last_success,last_attempt_at=excluded.last_attempt_at,
                     last_error=excluded.last_error,last_error_at=excluded.last_error_at,
                     next_allowed_at=excluded.next_allowed_at,backfill_state=excluded.backfill_state''',
                     (character_id, module.key, 'ok' if complete else 'partial', encrypted_data, int(complete),
                      now, attempt, warning or None, None, max(now + module.ttl, cache_until), encrypted_progress))


def sync_pilot(db: Database, settings: Settings, character_id: int) -> None:
    if not settings.pilot_data_enabled:
        return
    with sso.source_lock(character_id):
        cycle_started = time.monotonic()
        now = int(time.time())
        with db.connection() as conn:
            cooldown = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
            pause = conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_error_pause:{character_id}',)).fetchone()
            auth = conn.execute('SELECT * FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
            states = {r['module']: r for r in conn.execute('SELECT * FROM pilot_snapshots WHERE character_id=?', (character_id,)).fetchall()}
        if not auth or auth['state'] != 'ready' or (cooldown and int(cooldown['value']) > now) or (pause and int(pause['value']) > now):
            return
        _refresh_corporation(db, settings, character_id)
        with db.connection() as conn:
            cooldown = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
        if cooldown and int(cooldown['value']) > int(time.time()):
            return
        scopes = set(json.loads(auth['scopes']))
        due = [m for m in PILOT_MODULES.values() if m.scope in scopes and
               (m.key not in states or states[m.key]['next_allowed_at'] <= now)]
        # Unseen sections first, then the oldest attempt. Otherwise repeated
        # 403s in early catalog entries can starve every later section forever.
        due.sort(key=lambda m: (0, 0) if m.key not in states else (1, states[m.key]['last_attempt_at'] or 0))
        if due:
            try:
                token = sso.refresh_pilot(settings, db, character_id, due[0].scope)
            except sso.ExternalError as exc:
                _set_error(db, character_id, due[0], exc)
                return
            with db.connection() as conn:
                current = conn.execute('SELECT scopes,state FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
            if not current or current['state'] != 'ready':
                return
            scopes = set(json.loads(current['scopes']))
            for module in due[:MAX_MODULES_PER_CYCLE]:
                if time.monotonic() - cycle_started >= MAX_COLLECTION_SECONDS:
                    return
                if module.scope not in scopes:
                    _set_error(db, character_id, module, sso.ExternalError('Нет разрешения ESI для этого раздела.', status=403))
                    return
                attempt = int(time.time())
                try:
                    row = states.get(module.key)
                    progress = decrypt_json(settings, row['backfill_state']) if row and row['backfill_state'] else None
                    data, complete, warning, cache_until, progress = collect(settings, character_id, module, token, progress)
                    try:
                        _save_snapshot(db, settings, character_id, module, data, complete, warning, cache_until, progress, attempt)
                    except Exception as exc:
                        # The successful upstream responses may be cached even if
                        # encryption or the local transaction failed.
                        raise sso.ExternalError('Не удалось сохранить личные данные; предыдущие данные сохранены.',
                                                cache_until=max(cache_until, int(time.time()) + module.ttl)) from exc
                except sso.ExternalError as exc:
                    _set_error(db, character_id, module, exc)
                    if exc.status in (401, 403, 429):
                        return
        # Fetch at most one previously unseen body per cycle. This is separate
        # from headers, uses the same character lock and respects ESI cooldowns.
        if time.monotonic() - cycle_started < MAX_COLLECTION_SECONDS:
            sync_one_mail_body(db, settings, character_id)
        if time.monotonic() - cycle_started < MAX_COLLECTION_SECONDS:
            from .pilot_details import sync_one
            sync_one(db, settings, character_id)


class _PlainMail(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() in ('br', 'p', 'div', 'li'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag.lower() in ('p', 'div', 'li'):
            self.parts.append('\n')

    def handle_data(self, data):
        self.parts.append(data)


def plain_mail(value: str) -> str:
    parser = _PlainMail()
    parser.feed(value[:MAX_MAIL_BODY])
    parser.close()
    return ''.join(parser.parts).strip()[:MAX_MAIL_BODY]


def cached_mail_body(db: Database, settings: Settings, character_id: int, mail_id: int):
    """Return an archived body without ESI; caller holds the snapshot lock.

    A body is usable only for a known header while the mail snapshot and the
    personal grant are still valid. Missing bodies fall back to the normal
    on-demand path after the caller releases the snapshot lock.
    """
    with db.connection() as conn:
        row = conn.execute("""SELECT b.data_encrypted FROM pilot_mail_bodies b
                              JOIN pilot_history h ON h.character_id=b.character_id AND h.module='mail'
                                  AND h.record_id=CAST(b.mail_id AS TEXT)
                              JOIN pilot_snapshots s ON s.character_id=b.character_id AND s.module='mail'
                              JOIN pilot_authorizations a ON a.character_id=b.character_id
                              WHERE b.character_id=? AND b.mail_id=? AND b.data_encrypted IS NOT NULL
                                AND s.data_encrypted IS NOT NULL AND s.status!='forbidden'
                                AND a.state='ready'""", (character_id, mail_id)).fetchone()
    return decrypt_json(settings, row['data_encrypted']) if row else None


def mail_body(db: Database, settings: Settings, character_id: int, mail_id: int) -> dict:
    """Fetch one known header or return an already archived body. Lock required."""
    now = int(time.time())
    with db.connection() as conn:
        auth = conn.execute('SELECT state,scopes FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
        known = conn.execute("SELECT 1 FROM pilot_history WHERE character_id=? AND module='mail' AND record_id=?",
                             (character_id, str(mail_id))).fetchone()
        cached = conn.execute('SELECT * FROM pilot_mail_bodies WHERE character_id=? AND mail_id=?', (character_id, mail_id)).fetchone()
        throttle = conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_mail_next:{character_id}',)).fetchone()
        pause = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
        error_pause = conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_error_pause:{character_id}',)).fetchone()
    if not auth or auth['state'] != 'ready' or 'esi-mail.read_mail.v1' not in json.loads(auth['scopes']):
        raise sso.ExternalError('Нет действующего согласия для почты.', status=403)
    if not known:
        raise sso.ExternalError('Письмо не найдено или недоступно.', status=404)
    if cached and cached['data_encrypted']:
        return decrypt_json(settings, cached['data_encrypted'])
    if ((cached and cached['next_allowed_at'] > now) or (throttle and int(throttle['value']) > now)
            or (pause and int(pause['value']) > now) or (error_pause and int(error_pause['value']) > now)):
        raise sso.ExternalError('Подождите до следующего разрешённого запроса ESI.', status=429, retry_after=60)
    with db.connection() as conn:
        conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)', (f'pilot_mail_next:{character_id}', str(now + 4)))
    try:
        token = sso.refresh_pilot(settings, db, character_id, 'esi-mail.read_mail.v1')
        data, headers = sso.esi_get(settings, f'/characters/{character_id}/mail/{mail_id}', token)
        if not isinstance(data, dict) or not isinstance(data.get('body'), str) or not single_page_response(headers, data):
            raise sso.ExternalError('ESI вернул неполное содержимое письма.', successful_response=True,
                                    cache_until=cache_deadline(headers, time.time()))
        result = {'subject': str(data.get('subject') or '')[:1000], 'body': plain_mail(data['body']),
                  # Preserve EVE's original markup as inert text; React never
                  # renders it as HTML. This retains links/attributes too.
                  'body_source': data['body'][:MAX_MAIL_BODY],
                  'metadata': {key: value for key, value in data.items() if key not in ('body', 'subject')},
                  'truncated': len(data['body']) > MAX_MAIL_BODY}
        encrypted = encrypt_json(settings, result)
        with sso.snapshot_lock(character_id), db.connection() as conn:
            conn.execute('''INSERT INTO pilot_mail_bodies(character_id,mail_id,data_encrypted,last_success,next_allowed_at,last_error)
                         VALUES(?,?,?,?,?,NULL) ON CONFLICT(character_id,mail_id) DO UPDATE SET
                         data_encrypted=excluded.data_encrypted,last_success=excluded.last_success,
                         next_allowed_at=excluded.next_allowed_at,last_error=NULL''',
                         (character_id, mail_id, encrypted, now, max(now + 30, cache_deadline(headers, time.time()))))
        return result
    except sso.ExternalError as exc:
        delay = max(900, exc.retry_after, exc.cache_until - now, 86400 if exc.http_status == 404 else 0)
        with sso.snapshot_lock(character_id), db.connection() as conn:
            conn.execute('''INSERT INTO pilot_mail_bodies(character_id,mail_id,next_allowed_at,last_error)
                         VALUES(?,?,?,?) ON CONFLICT(character_id,mail_id) DO UPDATE SET
                         next_allowed_at=excluded.next_allowed_at,last_error=excluded.last_error''',
                         (character_id, mail_id, now + delay, exc.message[:500]))
            # Do not spend the error budget on a different letter every minute
            # during an outage or after a denied mail grant.
            conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)',
                         (f'pilot_mail_next:{character_id}', str(now + min(delay, 900))))
            if exc.status in (401, 403):
                conn.execute("UPDATE pilot_snapshots SET status='forbidden',last_error=?,last_error_at=?,next_allowed_at=MAX(next_allowed_at,?) WHERE character_id=? AND module='mail'",
                             (exc.message[:500], now, now + delay, character_id))
            if exc.status == 401:
                conn.execute("UPDATE pilot_authorizations SET state='reauthorize' WHERE character_id=?", (character_id,))
            if exc.status == 403:
                conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)',
                             (f'pilot_error_pause:{character_id}', str(now + 300)))
            if exc.status == 429:
                conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                             "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                             (str(now + delay),))
        raise


def sync_one_mail_body(db: Database, settings: Settings, character_id: int):
    now = int(time.time())
    with db.connection() as conn:
        row = conn.execute('''SELECT h.record_id FROM pilot_history h
                              JOIN pilot_snapshots s ON s.character_id=h.character_id AND s.module='mail' AND s.status IN ('ok','partial')
                              LEFT JOIN pilot_mail_bodies b ON b.character_id=h.character_id AND b.mail_id=CAST(h.record_id AS INTEGER)
                              WHERE h.character_id=? AND h.module='mail'
                                AND (b.mail_id IS NULL OR (b.data_encrypted IS NULL AND b.next_allowed_at<=?))
                              ORDER BY h.sort_key DESC,h.record_id DESC LIMIT 1''', (character_id, now)).fetchone()
    if not row:
        return
    try:
        mail_body(db, settings, character_id, _identifier(int(row['record_id'])))
    except (sso.ExternalError, ValueError):
        pass
