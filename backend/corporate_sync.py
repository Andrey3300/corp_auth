"""Opt-in bounded, encrypted snapshots for extra corporation ESI data.

Every path and scope comes from corporate_catalog. Incomplete snapshots never
replace a complete one; rolling histories are appended/updated by stable ID.
No events or game-changing ESI requests are produced by this collector.
"""
from __future__ import annotations

import json
import math
import time
import uuid

from . import sso
from .cache import cache_deadline, single_page_response
from .chronology import chronological_key
from .config import Settings
from .corporate_catalog import EXTENDED_CATEGORIES, EXTENDED_MODULES, REQUIRED_FIELDS, CorporateModule
from .db import Database
from .pilot_sync import MAX_ITEMS, _CursorRecords, _cursor, _header, decrypt_json, encrypt_json
from .sync import _lock, _page_cache_deadline

MAX_SNAPSHOT_PAGES = 50
HISTORY_PAGES_PER_CYCLE = 5
MAX_CURSOR_PAGES = 5
MAX_MODULES_PER_CYCLE = 2
MAX_COLLECTION_SECONDS = 60


def _id(module: CorporateModule, value) -> str:
    if module.kind == 'cursor':
        if not isinstance(value, str) or len(value) != 36:
            raise sso.ExternalError('ESI вернул некорректный идентификатор; прежние данные сохранены.')
        try:
            canonical = str(uuid.UUID(value))
        except ValueError as exc:
            raise sso.ExternalError('ESI вернул некорректный идентификатор; прежние данные сохранены.') from exc
        if value.lower() != canonical:
            raise sso.ExternalError('ESI вернул некорректный идентификатор; прежние данные сохранены.')
        return canonical
    if type(value) is not int or not 0 < value < 2**63:
        raise sso.ExternalError('ESI вернул некорректный идентификатор; прежние данные сохранены.')
    return str(value)


def _valid_fields(item: dict, fields) -> bool:
    for field, expected in fields:
        value = item.get(field)
        allowed = expected if isinstance(expected, tuple) else (expected,)
        # bool is not a valid integer, and NaN/Infinity are not JSON numbers.
        if type(value) not in allowed or (type(value) is float and not math.isfinite(value)):
            return False
    return True


def _validate_rows(module: CorporateModule, data: list) -> None:
    if len(data) > MAX_ITEMS or not all(isinstance(item, dict) for item in data):
        raise sso.ExternalError('ESI вернул неполный или слишком большой список; прежние данные сохранены.')
    ids = []
    for item in data:
        if not _valid_fields(item, REQUIRED_FIELDS[module.key]):
            raise sso.ExternalError('ESI вернул неполную запись; прежние данные сохранены.')
        if module.identity:
            ids.append(_id(module, item.get(module.identity)))
    if module.kind != 'cursor' and module.identity and len(set(ids)) != len(ids):
        raise sso.ExternalError('Страницы ESI перекрываются; прежние данные сохранены.', retry_after=60)


def collect(settings: Settings, corp_id: int, module: CorporateModule, token: str, progress=None):
    """Return data, complete, warning, cache deadline and encrypted checkpoint value."""
    path = module.path.format(corp_id=int(corp_id))
    progress = dict(progress) if isinstance(progress, dict) else {}
    cache_until = 0
    had_response = False
    started = time.monotonic()

    def request(params=None):
        nonlocal cache_until, had_response
        if time.monotonic() - started >= MAX_COLLECTION_SECONDS:
            raise sso.ExternalError('Запрос занял слишком много времени; прежние данные сохранены.', retry_after=60)
        result, headers = sso.esi_get(settings, path, token, params)
        had_response = True
        cache_until = max(cache_until, cache_deadline(headers, time.time()))
        # Cursor feeds are paginated via opaque tokens, not an X-Pages query.
        if module.kind != 'pages' and not single_page_response(headers, result):
            raise sso.ExternalError('ESI вернул неожиданное число страниц; прежние данные сохранены.')
        return result, headers

    try:
        complete, warning, next_progress = True, '', None
        if module.kind == 'pages':
            params = {'page': 1}
            if module.key == 'industry_jobs':
                params['include_completed'] = 'true'
            first, headers = request(params)
            if not isinstance(first, list):
                raise sso.ExternalError('ESI вернул неполный список; прежние данные сохранены.')
            try:
                pages = int(_header(headers, 'X-Pages'))
            except (TypeError, ValueError) as exc:
                raise sso.ExternalError('ESI не подтвердил число страниц; прежние данные сохранены.') from exc
            if pages == 0 and not first:
                return [], True, '', cache_until, None
            if not 1 <= pages <= 100000:
                raise sso.ExternalError('ESI вернул некорректное число страниц.')
            if not module.history and pages > MAX_SNAPSHOT_PAGES:
                raise sso.ExternalError('Снимок превышает лимит в 50 страниц; прежние данные сохранены.')
            if module.history:
                start = progress.get('page', 2)
                if type(start) is not int or start < 2 or start > pages:
                    start = 2
                end = min(pages, start + HISTORY_PAGES_PER_CYCLE - 2)
            else:
                start, end = 2, pages
            requested = max(1, end - start + 2)
            deadline = _page_cache_deadline(headers)
            modified = _header(headers, 'Last-Modified')
            if pages > 1 and deadline is not None and deadline <= time.time() + min(30, 2 + 2 * requested):
                raise sso.ExternalError('Кеш ESI скоро обновится; прежние данные сохранены.', retry_after=60)
            data = list(first)
            for page in range(start, end + 1):
                data_page, page_headers = request({**params, 'page': page})
                if not isinstance(data_page, list) or str(_header(page_headers, 'X-Pages')) != str(pages):
                    raise sso.ExternalError('Число страниц ESI изменилось; прежние данные сохранены.')
                page_modified = _header(page_headers, 'Last-Modified')
                if modified and page_modified and modified != page_modified:
                    raise sso.ExternalError('Страницы ESI относятся к разным снимкам.', retry_after=60)
                next_deadline = _page_cache_deadline(page_headers)
                if next_deadline is not None:
                    deadline = min(deadline, next_deadline) if deadline is not None else next_deadline
                if deadline is not None and deadline <= time.time():
                    raise sso.ExternalError('Кеш ESI изменился во время загрузки.', retry_after=60)
                data.extend(data_page)
                if len(data) > MAX_ITEMS:
                    raise sso.ExternalError('Ответ ESI слишком велик; прежние данные сохранены.')
            if end < pages:
                complete = False
                warning = 'Старые страницы ESI загружаются постепенно; архив может быть неполным.'
                next_progress = {'page': end + 1}
            _validate_rows(module, data)
        elif module.kind == 'cursor':
            data = _CursorRecords()
            after, before = _cursor(progress.get('after')), _cursor(progress.get('before'))
            began, done = bool(progress.get('started')), bool(progress.get('done'))

            def batch(direction=None, value=None):
                params = {'limit': 100}
                if module.key == 'projects':
                    params['state'] = 'All'
                if direction and value:
                    params[direction] = value
                response, _headers = request(params)
                if not isinstance(response, dict) or not isinstance(response.get(module.array_field), list):
                    raise sso.ExternalError('ESI вернул неполный список; прежние данные сохранены.')
                cursor = response.get('cursor') or {}
                if not isinstance(cursor, dict):
                    raise sso.ExternalError('ESI вернул некорректный указатель страниц.')
                return response[module.array_field], _cursor(cursor.get('before')), _cursor(cursor.get('after'))

            initial = not began or after is None
            first, first_before, first_after = batch('after' if not initial else None, after)
            data.add_forward(first)
            if initial:
                before, done, began = first_before, not first, bool(first)
            if first:
                if not first_after or first_after == after:
                    raise sso.ExternalError('ESI не подтвердил указатель новых записей.')
                after = first_after
            forward_pending = bool(first and progress.get('after'))
            budget = MAX_CURSOR_PAGES - 1
            for _ in range(min(2, budget) if forward_pending else 0):
                part, _older, newer = batch('after', after)
                budget -= 1
                data.add_forward(part)
                if not part:
                    forward_pending = False
                    break
                if not newer or newer == after:
                    raise sso.ExternalError('Указатель ESI не изменился.')
                after = newer
            while budget > 0 and not done and before:
                part, older, _newer = batch('before', before)
                budget -= 1
                data.add_before(part)
                if not part:
                    done = True
                    break
                if not older or older == before:
                    raise sso.ExternalError('Указатель ESI не изменился.')
                before = older
            if not done and not before:
                warning = 'ESI не подтвердил возможность загрузить старые страницы.'
            complete = done and not forward_pending and not warning
            if not complete and not warning:
                warning = 'Доступные страницы ESI загружаются постепенно.'
            next_progress = {'started': began, 'after': after, 'before': before, 'done': done}
            _validate_rows(module, data)
        else:
            data, headers = request()
            valid = ((module.kind == 'list' and isinstance(data, list)) or
                     (module.kind == 'object' and isinstance(data, dict)) or
                     (module.kind == 'scalar' and type(data) is int and data >= 0))
            if valid and module.kind == 'object':
                valid = _valid_fields(data, REQUIRED_FIELDS[module.key])
                # The enclosing object is required even for an empty list. A
                # malformed structure entry must not look like a valid snapshot.
                if valid and module.key in ('skyhooks', 'sovereignty_hubs'):
                    field = module.key
                    other = 'planet_id' if field == 'skyhooks' else 'solar_system_id'
                    children = data[field]
                    valid = (len(children) <= MAX_ITEMS and all(isinstance(item, dict) and
                             _valid_fields(item, (('id', int), (other, int))) and
                             0 < item['id'] < 2**63 and 0 < item[other] < 2**63 for item in children) and
                             len({item['id'] for item in children}) == len(children))
            if not valid:
                raise sso.ExternalError('ESI вернул неожиданный формат; прежние данные сохранены.')
            if isinstance(data, list):
                _validate_rows(module, data)
        return data, complete, warning, cache_until, next_progress
    except sso.ExternalError as exc:
        if had_response or exc.successful_response:
            exc.cache_until = max(exc.cache_until, cache_until, math.ceil(time.time()) + module.ttl)
        raise
    except Exception as exc:
        deadline = max(cache_until, math.ceil(time.time()) + module.ttl) if had_response else 0
        raise sso.ExternalError('Не удалось обработать ответ ESI; прежние данные сохранены.', cache_until=deadline) from exc


def _save(db: Database, settings: Settings, corp_id: int, module: CorporateModule, source_id: int,
          data, complete: bool, warning: str, cache_until: int, progress, attempt: int):
    now = int(time.time())
    encrypted = encrypt_json(settings, [] if module.history else data)
    checkpoint = encrypt_json(settings, progress) if progress is not None else None
    rows = []
    if module.history:
        for index, item in enumerate(data):
            identifier = _id(module, item.get(module.identity))
            sort = item.get(module.date_field) if module.date_field else None
            if not isinstance(sort, str) or not sort:
                sort = f'{int(identifier):020d}' if identifier.isdigit() else ''
            before = isinstance(data, _CursorRecords) and data.is_before(index)
            rows.append((corp_id, module.key, identifier, chronological_key(sort), encrypt_json(settings, item), now, before))
    with db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('''INSERT INTO corporate_extended_snapshots(corporation_id,module,status,data_encrypted,complete,last_success,last_attempt_at,
                        next_allowed_at,last_error,source_character_id,progress_encrypted,last_snapshot_count,retry_source_after)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL) ON CONFLICT(corporation_id,module) DO UPDATE SET
                        status=excluded.status,data_encrypted=excluded.data_encrypted,complete=excluded.complete,
                        last_success=excluded.last_success,last_attempt_at=excluded.last_attempt_at,
                        next_allowed_at=excluded.next_allowed_at,last_error=excluded.last_error,source_character_id=excluded.source_character_id,
                        progress_encrypted=excluded.progress_encrypted,last_snapshot_count=excluded.last_snapshot_count,retry_source_after=NULL''',
                     (corp_id, module.key, 'ok' if complete else 'partial', encrypted, int(complete), now, attempt,
                      max(math.ceil(time.time()) + module.ttl, cache_until), warning or None, source_id, checkpoint,
                      len(data) if isinstance(data, list) else None))
        for row in rows:
            sql = '''INSERT INTO corporate_extended_history(corporation_id,module,record_id,sort_key,data_encrypted,observed_at)
                     VALUES(?,?,?,?,?,?) ON CONFLICT(corporation_id,module,record_id)'''
            sql += (' DO NOTHING' if row[6] else ''' DO UPDATE SET sort_key=excluded.sort_key,
                    data_encrypted=excluded.data_encrypted,observed_at=excluded.observed_at''')
            conn.execute(sql, row[:6])


def _error(db: Database, corp_id: int, module: CorporateModule, exc: sso.ExternalError, *,
           status: str = 'error', retry_source_after=None):
    now = int(time.time())
    delay = max(900, exc.retry_after, exc.cache_until - now)
    with db.connection() as conn:
        conn.execute('''INSERT INTO corporate_extended_snapshots(corporation_id,module,status,last_attempt_at,next_allowed_at,last_error,retry_source_after)
                        VALUES(?,?,?,?,?,?,?) ON CONFLICT(corporation_id,module) DO UPDATE SET
                        status=CASE WHEN corporate_extended_snapshots.status='forbidden' THEN 'forbidden' ELSE excluded.status END,
                        last_attempt_at=excluded.last_attempt_at,next_allowed_at=excluded.next_allowed_at,
                        last_error=excluded.last_error,retry_source_after=excluded.retry_source_after''',
                     (corp_id, module.key, status, now, now + delay, exc.message[:500], retry_source_after))
        if exc.status == 429:
            conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                         "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                         (str(now + delay),))


def sync_module(db: Database, settings: Settings, corp_id: int, key: str) -> str:
    module = EXTENDED_MODULES.get(key)
    if not settings.corporate_extended_enabled or not module:
        return 'disabled'
    lock = _lock(corp_id, 'extended:' + key)
    if not lock.acquire(blocking=False):
        return 'running'
    try:
        now = int(time.time())
        with db.connection() as conn:
            pause = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
            state = conn.execute('SELECT * FROM corporate_extended_snapshots WHERE corporation_id=? AND module=?', (corp_id, key)).fetchone()
            sources = conn.execute("SELECT character_id,scopes FROM sources WHERE corporation_id=? AND state='ready' ORDER BY updated_at DESC",
                                   (corp_id,)).fetchall()
        if pause and int(pause['value']) > now:
            return 'rate_limited'
        if state and state['next_allowed_at'] > now:
            return 'cached'
        candidates = [r['character_id'] for r in sources if module.scope in json.loads(r['scopes'])]
        if not candidates:
            _error(db, corp_id, module, sso.ExternalError('Нет авторизованного источника с нужным scope.', retry_after=3600), status='no_source')
            return 'no_source'
        if state and state['retry_source_after'] in candidates:
            n = candidates.index(state['retry_source_after']) + 1
            candidates = candidates[n:] + candidates[:n]
        try:
            progress = decrypt_json(settings, state['progress_encrypted']) if state and state['progress_encrypted'] else None
        except sso.ExternalError as exc:
            _error(db, corp_id, module, exc)
            return 'error'
        errors = []
        for source_id in candidates:
            try:
                with sso.source_lock(source_id):
                    # The candidate may have been moved or unlinked while waiting.
                    with db.connection() as conn:
                        source = conn.execute("SELECT corporation_id,scopes,state FROM sources WHERE character_id=?", (source_id,)).fetchone()
                    if not source or source['state'] != 'ready' or source['corporation_id'] != corp_id or module.scope not in json.loads(source['scopes']):
                        continue
                    token = sso.refresh_source(settings, db, source_id, module.scope)
                    data, complete, warning, cache_until, progress = collect(settings, corp_id, module, token, progress)
                    try:
                        _save(db, settings, corp_id, module, source_id, data, complete, warning, cache_until, progress, now)
                    except Exception as exc:
                        raise sso.ExternalError('Не удалось сохранить корпоративные данные; прежние данные сохранены.',
                                                cache_until=max(cache_until, math.ceil(time.time()) + module.ttl)) from exc
                return 'ok' if complete else 'partial'
            except sso.ExternalError as exc:
                errors.append((source_id, exc))
                if exc.status not in (401, 403) or exc.cache_until > time.time():
                    break
        if not errors:
            _error(db, corp_id, module, sso.ExternalError('Источник изменился; повторим позже.', retry_after=900), status='no_source')
            return 'no_source'
        source_id, last = errors[-1]
        status = 'forbidden' if all(e.status in (401, 403) for _, e in errors) else 'error'
        _error(db, corp_id, module, last, status=status, retry_source_after=source_id if last.cache_until > time.time() else None)
        return status
    finally:
        lock.release()


def sync_corporation(db: Database, settings: Settings, corp_id: int) -> None:
    if not settings.corporate_extended_enabled:
        return
    now = int(time.time())
    with db.connection() as conn:
        states = {r['module']: r for r in conn.execute('SELECT module,next_allowed_at,last_attempt_at FROM corporate_extended_snapshots WHERE corporation_id=?', (corp_id,))}
    due = [m for m in EXTENDED_MODULES.values() if m.key not in states or states[m.key]['next_allowed_at'] <= now]
    due.sort(key=lambda m: (0, 0) if m.key not in states else (1, states[m.key]['last_attempt_at'] or 0))
    for module in due[:MAX_MODULES_PER_CYCLE]:
        if sync_module(db, settings, corp_id, module.key) == 'rate_limited':
            break


def categories(db: Database, corp_id: int, permissions: set[str]) -> list[dict]:
    with db.connection() as conn:
        states = {r['module']: r for r in conn.execute('SELECT * FROM corporate_extended_snapshots WHERE corporation_id=?', (corp_id,))}
    result = []
    for key, (label, description) in EXTENDED_CATEGORIES.items():
        if key not in permissions:
            continue
        modules = []
        for module in EXTENDED_MODULES.values():
            if module.category != key:
                continue
            row = states.get(module.key)
            modules.append({'key': module.key, 'label': module.label, 'scope': module.scope,
                            'history': module.history, 'note': module.note,
                            'status': row['status'] if row else 'waiting',
                            'complete': bool(row['complete']) if row else False,
                            'last_success': row['last_success'] if row else None,
                            'last_error': row['last_error'] if row else None,
                            'next_allowed_at': row['next_allowed_at'] if row else None,
                            'last_snapshot_count': row['last_snapshot_count'] if row else None})
        result.append({'id': key, 'label': label, 'description': description, 'modules': modules})
    return result


def module_data(db: Database, settings: Settings, corp_id: int, module: CorporateModule, offset: int, limit: int) -> dict:
    with db.connection() as conn:
        row = conn.execute('SELECT * FROM corporate_extended_snapshots WHERE corporation_id=? AND module=?', (corp_id, module.key)).fetchone()
    if not row or not row['data_encrypted'] or row['status'] == 'forbidden':
        return {'items': None, 'total': None, 'offset': offset, 'status': row['status'] if row else 'waiting', 'complete': False}
    if module.history:
        with db.connection() as conn:
            total = conn.execute('SELECT COUNT(*) FROM corporate_extended_history WHERE corporation_id=? AND module=?', (corp_id, module.key)).fetchone()[0]
            rows = conn.execute('''SELECT data_encrypted FROM corporate_extended_history WHERE corporation_id=? AND module=?
                                   ORDER BY sort_key DESC,record_id DESC LIMIT ? OFFSET ?''', (corp_id, module.key, limit, offset)).fetchall()
        data = [decrypt_json(settings, item['data_encrypted']) for item in rows]
    else:
        data = decrypt_json(settings, row['data_encrypted'])
        total = len(data) if isinstance(data, list) else None
        if isinstance(data, list):
            data = data[offset:offset + limit]
    return {'items': data, 'total': total, 'offset': offset, 'status': row['status'],
            'complete': bool(row['complete']), 'last_success': row['last_success'], 'last_error': row['last_error']}
