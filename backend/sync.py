"""Bounded read-only ESI synchronization; no incomplete roster is treated as deletion."""
from __future__ import annotations

import json
import math
import re
import threading
import time
from email.utils import parsedate_to_datetime
from typing import Any

from .cache import cache_deadline, single_page_response
from .config import Settings
from .constants import MODULE_SCOPES, MODULE_TTL
from .db import Database, dump
from .sso import ExternalError, esi_get, esi_names, refresh_source, source_lock

_LOCKS: dict[tuple[int, str], threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_DISCORD_LOCK = threading.Lock()
MAX_PAGES = 100
MAX_TRANSACTION_PAGES = 5


def _lock(corp_id: int, module: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault((corp_id, module), threading.Lock())


def _header(headers, name):
    return next((value for key, value in headers.items() if str(key).lower() == name.lower()), None)


def _page_cache_deadline(headers) -> float | None:
    """Estimate when a cached page can change; unavailable headers stay unknown."""
    lowered = {str(key).lower(): value for key, value in headers.items()}
    deadlines = []
    expires = lowered.get('expires')
    if expires:
        try:
            deadlines.append(parsedate_to_datetime(expires).timestamp())
        except (ValueError, TypeError, OverflowError, OSError, AttributeError):
            pass
    match = re.search(r'(?:^|,)\s*max-age\s*=\s*(\d+)', lowered.get('cache-control', ''), re.I)
    if match:
        try:
            age = max(0, int(lowered.get('age', '0')))
        except (ValueError, TypeError):
            age = 0
        deadlines.append(time.time() + int(match.group(1)) - age)
    return min(deadlines) if deadlines else None


def _pages(settings: Settings, path: str, token: str, extra: dict | None = None, note_cache=None) -> list:
    params = dict(extra or {})
    params['page'] = 1
    data, headers = esi_get(settings, path, token, params)
    if note_cache:
        note_cache(headers)
    if not isinstance(data, list):
        raise ExternalError('Неожиданный формат ответа ESI; прежние данные сохранены.')
    try:
        # A missing or changing page count must not be mistaken for a complete snapshot.
        pages = int(_header(headers, 'X-Pages'))
    except (TypeError, ValueError) as exc:
        raise ExternalError('ESI не подтвердил число страниц; прежние данные сохранены.') from exc
    if pages == 0 and not data:
        return []
    if pages < 1 or pages > MAX_PAGES:
        raise ExternalError('Число страниц ESI некорректно или слишком велико; полная синхронизация не завершена.')
    deadline = _page_cache_deadline(headers)
    modified = _header(headers, 'Last-Modified')
    if pages > 1 and deadline is not None and deadline <= time.time() + min(30, 2 + 2 * pages):
        # Fetching successive pages across a cache refresh can silently omit rows.
        raise ExternalError('Кеш ESI скоро обновится; полный снимок будет повторён позже.', retry_after=60)
    result = list(data)
    for page in range(2, pages + 1):
        params['page'] = page
        part, page_headers = esi_get(settings, path, token, params)
        if note_cache:
            note_cache(page_headers)
        if not isinstance(part, list) or str(_header(page_headers, 'X-Pages')) != str(pages):
            raise ExternalError('Число страниц ESI изменилось; прежние данные сохранены.')
        page_modified = _header(page_headers, 'Last-Modified')
        if modified and page_modified and modified != page_modified:
            raise ExternalError('Страницы ESI относятся к разным снимкам; прежние данные сохранены.', retry_after=60)
        next_deadline = _page_cache_deadline(page_headers)
        if next_deadline is not None:
            deadline = min(deadline, next_deadline) if deadline is not None else next_deadline
        if deadline is not None and deadline <= time.time():
            raise ExternalError('Кеш ESI изменился во время получения страниц; прежние данные сохранены.', retry_after=60)
        result.extend(part)
    return result


def _int_id(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**63:
        raise ExternalError('В ответе ESI отсутствует корректный идентификатор.')
    return value


def _require_objects(items: list) -> None:
    if not all(isinstance(item, dict) for item in items):
        raise ExternalError('Неполная выдача ESI; прежние данные сохранены.')


def _require_unique_objects(items: list, id_key: str) -> None:
    """Reject overlaps instead of treating a changing paginated result as complete."""
    _require_objects(items)
    identifiers = [_int_id(item.get(id_key)) for item in items]
    if len(set(identifiers)) != len(identifiers):
        raise ExternalError('Страницы ESI перекрываются; прежние данные сохранены.', retry_after=60)


def collect(settings: Settings, corp_id: int, module: str, token: str):
    base = f'/corporations/{int(corp_id)}'
    records: dict[str, dict] = {}
    complete, warning = True, ''
    cache_until = 0
    had_response = False

    def note_cache(headers):
        nonlocal cache_until, had_response
        had_response = True
        # Respect upstream cache hints in addition to our conservative minimum TTL.
        cache_until = max(cache_until, cache_deadline(headers, time.time()))

    try:
        if module == 'members':
            ids, headers = esi_get(settings, base + '/members', token)
            note_cache(headers)
            if not isinstance(ids, list) or not single_page_response(headers, ids):
                raise ExternalError('Не удалось получить полный список участников.')
            ids = [_int_id(i) for i in ids]
            if len(set(ids)) != len(ids):
                raise ExternalError('Список участников ESI содержит повторы; прежние данные сохранены.', retry_after=60)
            names = esi_names(settings, ids)
            records = {str(i): {'id': i, 'name': names.get(i, '')} for i in ids}
        elif module == 'contracts':
            items = _pages(settings, base + '/contracts', token, note_cache=note_cache)
            _require_unique_objects(items, 'contract_id')
            for item in items:
                records[str(_int_id(item.get('contract_id')))] = item
        elif module == 'citadels':
            items = _pages(settings, base + '/structures', token, note_cache=note_cache)
            _require_unique_objects(items, 'structure_id')
            ids = [item.get(k) for item in items for k in ('type_id', 'system_id') if isinstance(item.get(k), int)]
            names = esi_names(settings, ids)
            for item in items:
                item = dict(item)
                item['system_name'] = names.get(item.get('system_id'), '')
                item['type_name'] = names.get(item.get('type_id'), '')
                records[str(_int_id(item.get('structure_id')))] = item
        elif module == 'pos':
            try:
                items = _pages(settings, base + '/starbases', token, note_cache=note_cache)
            except ExternalError as exc:
                raise ExternalError('Запрос списка POS: ' + exc.message, status=exc.status,
                                    retry_after=exc.retry_after, http_status=exc.http_status,
                                    cache_until=exc.cache_until, successful_response=exc.successful_response) from exc
            _require_unique_objects(items, 'starbase_id')
            ids = [item.get(k) for item in items for k in ('type_id', 'system_id') if isinstance(item.get(k), int)]
            names = esi_names(settings, ids)
            for item in items:
                starbase_id = _int_id(item.get('starbase_id'))
                system_id = _int_id(item.get('system_id'))
                try:
                    detail, headers = esi_get(settings, base + f'/starbases/{starbase_id}', token, {'system_id': system_id})
                except ExternalError as exc:
                    # Distinguish a refusal on one POS's details from the POS list.
                    raise ExternalError('Запрос деталей POS: ' + exc.message, status=exc.status,
                                        retry_after=exc.retry_after, http_status=exc.http_status,
                                        cache_until=exc.cache_until, successful_response=exc.successful_response) from exc
                note_cache(headers)
                if not isinstance(detail, dict) or not single_page_response(headers, detail):
                    raise ExternalError('Неполные данные POS; прежний список сохранён.')
                item = dict(item)
                item.update({'system_name': names.get(system_id, ''), 'type_name': names.get(item.get('type_id'), ''),
                             'fuels': detail.get('fuels', [])})
                records[str(starbase_id)] = item
        elif module == 'wallets':
            items, headers = esi_get(settings, base + '/wallets', token)
            note_cache(headers)
            if not isinstance(items, list) or not single_page_response(headers, items):
                raise ExternalError('Не удалось получить балансы кошельков.')
            _require_unique_objects(items, 'division')
            for item in items:
                division = _int_id(item.get('division'))
                records[str(division)] = item
        elif module == 'journal':
            for division in range(1, 8):
                items = _pages(settings, base + f'/wallets/{division}/journal', token, note_cache=note_cache)
                _require_unique_objects(items, 'id')
                for item in items:
                    entry_id = _int_id(item.get('id'))
                    records[f'{division}:{entry_id}'] = {**item, 'division': division}
        elif module == 'transactions':
            for division in range(1, 8):
                seen: set[int] = set()
                cursor = None
                exhausted = False
                for _ in range(MAX_TRANSACTION_PAGES):
                    params = {'from_id': cursor} if cursor is not None else None
                    items, headers = esi_get(settings, base + f'/wallets/{division}/transactions', token, params)
                    note_cache(headers)
                    if not isinstance(items, list) or not single_page_response(headers, items):
                        raise ExternalError('Неполный список транзакций; прежние данные сохранены.')
                    _require_objects(items)
                    if not items:
                        exhausted = True
                        break
                    new_ids = []
                    for item in items:
                        tx_id = _int_id(item.get('transaction_id'))
                        if tx_id not in seen:
                            records[f'{division}:{tx_id}'] = {**item, 'division': division}
                            new_ids.append(tx_id)
                            seen.add(tx_id)
                    last_id = _int_id(items[-1].get('transaction_id'))
                    if not new_ids or cursor == last_id:
                        exhausted = True
                        break
                    cursor = last_id
                if not exhausted:
                    complete = False
            if not complete:
                warning = 'Получена ограниченная выборка транзакций; более старая история может отсутствовать.'
        else:
            raise ExternalError('Неизвестный раздел синхронизации')
    except ExternalError as exc:
        if had_response or exc.successful_response:
            # A later page/detail failed; do not re-fetch earlier cached pages
            # before their observed cache deadline or the module's minimum TTL.
            exc.cache_until = max(exc.cache_until, cache_until, math.ceil(time.time()) + MODULE_TTL[module])
        raise
    except Exception as exc:
        deadline = max(cache_until, math.ceil(time.time()) + MODULE_TTL[module]) if had_response else 0
        raise ExternalError('Внутренняя ошибка синхронизации. Предыдущие данные сохранены.',
                            cache_until=deadline) from exc
    return records, complete, warning, cache_until


def _event(conn, settings: Settings, corp_id: int, module: str, kind: str, record_id: str, revision: int, description: str, now: int):
    delivery = 'pending' if settings.discord_bot_token and settings.discord_channel_id else 'not_configured'
    conn.execute('INSERT OR IGNORE INTO events(corporation_id,module,kind,record_id,revision,description,created_at,delivery_state) VALUES(?,?,?,?,?,?,?,?)',
                 (corp_id, module, kind, record_id, revision, description[:500], now, delivery))


def apply_snapshot(db: Database, settings: Settings, corp_id: int, module: str, source_id: int,
                   records: dict[str, dict], complete: bool = True, warning: str = '', cache_until: int = 0) -> None:
    now = int(time.time())
    with db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        state = conn.execute('SELECT * FROM sync_states WHERE corporation_id=? AND module=?', (corp_id, module)).fetchone()
        revision = (int(state['revision']) if state else 0) + 1
        baseline = bool(state and state['revision'] > 0)
        old_rows = conn.execute('SELECT record_id,data FROM records WHERE corporation_id=? AND module=?', (corp_id, module)).fetchall()
        old = {row['record_id']: json.loads(row['data']) for row in old_rows}
        # ESI name lookups can fail independently; keep previously resolved names.
        for rid, item in records.items():
            previous = old.get(rid, {})
            for field in ('name', 'system_name', 'type_name'):
                if not item.get(field) and previous.get(field):
                    item[field] = previous[field]
        if baseline and complete and module == 'members':
            for rid in records.keys() - old.keys():
                name = records[rid].get('name') or f'Персонаж #{rid}'
                _event(conn, settings, corp_id, module, 'joined', rid, revision, f'{name}: вступление в корпорацию', now)
            for rid in old.keys() - records.keys():
                name = old[rid].get('name') or f'Персонаж #{rid}'
                _event(conn, settings, corp_id, module, 'left', rid, revision, f'{name}: выход из корпорации', now)
        if baseline and complete and module == 'contracts':
            for rid, item in records.items():
                if rid not in old:
                    _event(conn, settings, corp_id, module, 'new', rid, revision, f'Новый корпоративный контракт #{rid}', now)
                elif item.get('status') != old[rid].get('status'):
                    _event(conn, settings, corp_id, module, 'changed', rid, revision, f'Изменён статус контракта #{rid}', now)
        if baseline and complete and module in ('citadels', 'pos'):
            for rid, item in records.items():
                if rid in old and item.get('state') != old[rid].get('state'):
                    name = item.get('name') or item.get('type_name') or f'Структура #{rid}'
                    _event(conn, settings, corp_id, module, 'changed', rid, revision, f'Изменилось состояние: {name}', now)
        for rid, item in records.items():
            if module == 'contracts':
                # Arrival in this snapshot proves it is current, independently of
                # wall-clock precision or the status recorded by ESI.
                item['_archived'] = False
            conn.execute('INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(?,?,?,?,?) '
                         'ON CONFLICT(corporation_id,module,record_id) DO UPDATE SET data=excluded.data,observed_at=excluded.observed_at',
                         (corp_id, module, str(rid), dump(item), now))
        if complete and module == 'contracts':
            # An omitted contract may simply have aged out of ESI's response.
            # Retain its last known status, but do not count it as current. Using
            # an explicit marker also works if two snapshots occur in one second.
            for rid in old.keys() - records.keys():
                archived = {**old[rid], '_archived': True}
                conn.execute('UPDATE records SET data=? WHERE corporation_id=? AND module=? AND record_id=?',
                             (dump(archived), corp_id, module, rid))
        # Only truly complete inventory-like lists can remove stale entries.
        # Contracts age out of ESI and financial history is append-only, so retain those.
        if complete and module in ('members', 'citadels', 'pos', 'wallets'):
            for rid in old.keys() - records.keys():
                conn.execute('DELETE FROM records WHERE corporation_id=? AND module=? AND record_id=?', (corp_id, module, rid))
                if module == 'members':
                    # A public cache entry for an unlinked roster-only identity
                    # no longer has a reason to persist after its last roster.
                    conn.execute('''DELETE FROM pilot_public_cache WHERE CAST(character_id AS TEXT)=?
                                    AND NOT EXISTS (SELECT 1 FROM characters c WHERE c.id=pilot_public_cache.character_id)
                                    AND NOT EXISTS (SELECT 1 FROM records r WHERE r.module='members'
                                                    AND r.record_id=CAST(pilot_public_cache.character_id AS TEXT))''', (rid,))
        status = 'ok' if complete else 'partial'
        conn.execute('INSERT INTO sync_states(corporation_id,module,status,last_success,next_allowed_at,last_error,source_character_id,complete,revision,last_snapshot_count) '
                     'VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(corporation_id,module) DO UPDATE SET status=excluded.status,last_success=excluded.last_success,'
                     'next_allowed_at=excluded.next_allowed_at,last_error=excluded.last_error,source_character_id=excluded.source_character_id,'
                     'complete=excluded.complete,revision=excluded.revision,last_snapshot_count=excluded.last_snapshot_count,'
                     'retry_source_after=NULL,last_error_at=NULL',
                     (corp_id, module, status, now, max(math.ceil(time.time()) + MODULE_TTL[module], cache_until), warning or None, source_id, int(complete), revision, len(records)))


def _record_error(db: Database, corp_id: int, module: str, message: str, retry_after: int,
                  status: str = 'error', retry_source_after: int | None = None) -> None:
    now = int(time.time())
    with db.connection() as conn:
        conn.execute('INSERT INTO sync_states(corporation_id,module,status,next_allowed_at,last_error,complete,revision,retry_source_after,last_error_at) VALUES(?,?,?,?,?,0,0,?,?) '
                     'ON CONFLICT(corporation_id,module) DO UPDATE SET status=excluded.status,next_allowed_at=excluded.next_allowed_at,'
                     'last_error=excluded.last_error,retry_source_after=excluded.retry_source_after,last_error_at=excluded.last_error_at',
                     (corp_id, module, status, now + max(60, retry_after), message[:500], retry_source_after, now))


def sync_module(db: Database, settings: Settings, corp_id: int, module: str) -> str:
    if module not in MODULE_SCOPES:
        return 'unknown'
    lock = _lock(corp_id, module)
    if not lock.acquire(blocking=False):
        return 'running'
    try:
        now = int(time.time())
        with db.connection() as conn:
            cooldown = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
            if cooldown and int(cooldown['value']) > now:
                return 'rate_limited'
            state = conn.execute('SELECT * FROM sync_states WHERE corporation_id=? AND module=?', (corp_id, module)).fetchone()
            if state and state['next_allowed_at'] and state['next_allowed_at'] > now:
                return 'cached'
            sources = conn.execute('SELECT character_id,scopes FROM sources WHERE corporation_id=? AND state=? ORDER BY updated_at DESC',
                                   (corp_id, 'ready')).fetchall()
        candidates = [r['character_id'] for r in sources if MODULE_SCOPES[module] in json.loads(r['scopes'])]
        if not candidates:
            _record_error(db, corp_id, module, 'Нет авторизованного источника с нужным разрешением.', 3600, 'no_source')
            return 'no_source'
        if state and state['retry_source_after'] in candidates:
            # An earlier source failed after receiving a cacheable page. Try a
            # different one when the shared cooldown ends, rather than refetching
            # that page immediately or permanently starving the backup.
            index = candidates.index(state['retry_source_after']) + 1
            candidates = candidates[index:] + candidates[:index]
        with db.connection() as conn:
            # Start of this module's synchronization with its source candidates,
            # not proof that an ESI call occurred: SSO/local checks can fail first.
            conn.execute("INSERT INTO sync_states(corporation_id,module,status,complete,revision,last_attempt_at) VALUES(?,?,'running',0,0,?) "
                         "ON CONFLICT(corporation_id,module) DO UPDATE SET status='running',last_error=NULL,"
                         "last_attempt_at=excluded.last_attempt_at,last_error_at=NULL", (corp_id, module, int(time.time())))
        last_error = None
        last_stage, last_source, retry_source_after = '', None, None
        for source_id in candidates:
            stage = 'Проверка или обновление авторизации'
            try:
                with source_lock(source_id):
                    token = refresh_source(settings, db, source_id, MODULE_SCOPES[module])
                    stage = 'Получение данных ESI'
                    records, complete, warning, cache_until = collect(settings, corp_id, module, token)
                    stage = 'Сохранение снимка'
                    try:
                        apply_snapshot(db, settings, corp_id, module, source_id, records, complete, warning, cache_until)
                    except Exception as exc:
                        # Collection succeeded, so its pages may be cached even if
                        # the local database rejected the snapshot transaction.
                        raise ExternalError('Не удалось сохранить снимок. Предыдущие данные сохранены.',
                                            cache_until=max(cache_until, math.ceil(time.time()) + MODULE_TTL[module])) from exc
                return 'ok' if complete else 'partial'
            except ExternalError as exc:
                last_error, last_stage, last_source = exc, stage, source_id
                if exc.status in (401, 403) and exc.cache_until > int(time.time()):
                    retry_source_after = source_id
                    break
                if exc.status not in (401, 403):
                    break
        if last_error:
            # Only static, safe context is stored: never the raw URL, body or token.
            # HTTP status is distinct from local 401/403 classifications.
            http_status = f', HTTP {last_error.http_status}' if last_error.http_status is not None else ''
            message = f'{last_stage} (источник #{last_source}{http_status}): {last_error.message}'
            if last_stage == 'Получение данных ESI' and last_error.http_status == 403:
                # refresh_source returned only after checking these claims; this
                # does not establish the character's current corporation or roles.
                message += ' Подпись, персонаж, владелец и scope токена прошли локальную проверку; роль и членство она не подтверждает.'
            if retry_source_after is not None and len(candidates) > 1:
                message += ' Резервный источник будет проверен после истечения кеша.'
            delay = max(last_error.retry_after or 900, last_error.cache_until - int(time.time()))
            _record_error(db, corp_id, module, message, delay, retry_source_after=retry_source_after)
            if last_error.status == 429:
                # Conservative global pause avoids hammering other modules or corporations
                # while a shared/IP error limit may also be in effect.
                until = int(time.time()) + max(60, last_error.retry_after or 900)
                with db.connection() as conn:
                    conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                                 "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(app_metadata.value AS INTEGER),CAST(excluded.value AS INTEGER))", (str(until),))
                return 'rate_limited'
        return 'error'
    except Exception:
        # Do not write request URLs, tokens, or exception representations to logs.
        _record_error(db, corp_id, module, 'Внутренняя ошибка синхронизации. Предыдущие данные сохранены.', 900)
        return 'error'
    finally:
        lock.release()


def sync_corporation(db: Database, settings: Settings, corp_id: int) -> None:
    for module in MODULE_SCOPES:
        if sync_module(db, settings, corp_id, module) == 'rate_limited':
            break
    deliver_pending(db, settings)


def _discord_delay(value, default: int = 60) -> int:
    try:
        seconds = float(value)
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError('invalid delay')
        return max(1, min(86400, math.ceil(seconds)))
    except (ValueError, TypeError, OverflowError):
        return default


def _set_discord_cooldown(conn, delay: int) -> None:
    until = math.ceil(time.time() + delay)
    conn.execute("INSERT INTO app_metadata(key,value) VALUES('discord_cooldown_until',?) "
                 "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(app_metadata.value AS INTEGER),CAST(excluded.value AS INTEGER))", (str(until),))


def _discord_paused(conn) -> bool:
    row = conn.execute("SELECT value FROM app_metadata WHERE key='discord_cooldown_until'").fetchone()
    return bool(row and int(row['value']) > time.time())


def send_discord(settings: Settings, text: str) -> tuple[str, str, int]:
    """Return state, safe message, and a recommended global pause in seconds."""
    if not settings.discord_bot_token or not settings.discord_channel_id:
        return 'not_configured', 'Discord ещё не настроен.', 0
    import httpx
    try:
        response = httpx.post(f'https://discord.com/api/v10/channels/{settings.discord_channel_id}/messages',
                              headers={'Authorization': 'Bot ' + settings.discord_bot_token, 'User-Agent': settings.user_agent},
                              json={'content': text[:1800], 'allowed_mentions': {'parse': []}}, timeout=15,
                              follow_redirects=False)
    except httpx.HTTPError:
        # It may have been delivered despite a timeout. Do not auto-retry this event;
        # pause the queue instead of marking every later message uncertain too.
        return 'uncertain', 'Ответ Discord не получен; доставка не подтверждена.', 60
    if 200 <= response.status_code < 300:
        pause = _discord_delay(response.headers.get('X-RateLimit-Reset-After')) if response.headers.get('X-RateLimit-Remaining') == '0' else 0
        return 'sent', '', pause
    if response.status_code == 429:
        retry = response.headers.get('Retry-After')
        if retry is None:
            try:
                retry = response.json().get('retry_after')
            except (ValueError, AttributeError):
                pass
        return 'rate_limited', 'Discord ограничил частоту отправки; сообщение ожидает повтора.', _discord_delay(retry)
    if response.status_code >= 500:
        return 'uncertain', 'Ошибка сервера Discord; доставка не подтверждена.', 60
    # Avoid repeatedly hitting Discord with bad credentials or channel permissions.
    pause = 300 if response.status_code in (401, 403, 404) else 0
    return 'failed', 'Discord отклонил сообщение. Проверьте права бота и канал.', pause


def test_discord(db: Database, settings: Settings, text: str) -> tuple[str, str]:
    if not settings.discord_bot_token or not settings.discord_channel_id:
        state, message, _ = send_discord(settings, text)
        return state, message
    if not _DISCORD_LOCK.acquire(blocking=False):
        return 'busy', 'Отправка в Discord уже выполняется; повторите позже.'
    try:
        with db.connection() as conn:
            if _discord_paused(conn):
                return 'rate_limited', 'Отправка в Discord временно приостановлена; повторите позже.'
        state, message, delay = send_discord(settings, text)
        if delay:
            with db.connection() as conn:
                _set_discord_cooldown(conn, delay)
        return state, message
    finally:
        _DISCORD_LOCK.release()


def deliver_pending(db: Database, settings: Settings) -> None:
    if not settings.discord_bot_token or not settings.discord_channel_id:
        return
    # Manual and worker syncs can finish concurrently; never send parallel bursts.
    if not _DISCORD_LOCK.acquire(blocking=False):
        return
    try:
        while True:
            with db.connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                if _discord_paused(conn):
                    return
                row = conn.execute("SELECT e.*,c.name AS corp_name FROM events e JOIN corporations c ON c.id=e.corporation_id WHERE e.delivery_state='pending' ORDER BY e.id LIMIT 1").fetchone()
                if not row:
                    return
                conn.execute("UPDATE events SET delivery_state='sending' WHERE id=? AND delivery_state='pending'", (row['id'],))
            state, error, delay = send_discord(settings, f"[КОРПУС] {row['corp_name']}: {row['description']}")
            with db.connection() as conn:
                # A 429 is a definite rejection, so it is safe to leave in the queue;
                # ambiguous outcomes are terminal to prevent duplicate notifications.
                final_state = 'pending' if state == 'rate_limited' else state
                conn.execute('UPDATE events SET delivery_state=?,delivery_error=? WHERE id=?', (final_state, error or None, row['id']))
                if delay:
                    _set_discord_cooldown(conn, delay)
            if delay:
                return
    finally:
        _DISCORD_LOCK.release()
