"""Read-only details for already observed corporate contracts.

The caller can choose only an observed contract ID and the fixed items/bids
kind. This collector never creates or changes a game contract. Website ACL and
CSRF are checked by the HTTP layer both before and after network requests.
"""
from __future__ import annotations

import json
import math
import time

from . import sso
from .cache import cache_deadline
from .config import Settings
from .constants import CONTRACTS_SCOPE
from .db import Database
from .pilot_sync import MAX_ITEMS, _header, decrypt_json, encrypt_json
from .sync import _lock, _page_cache_deadline

KINDS = ('items', 'bids')
TTL = 3600
MAX_PAGES = 50
MAX_SECONDS = 60


def require_parent(db: Database, corp_id: int, contract_id: int, kind: str) -> None:
    if kind not in KINDS or type(contract_id) is not int or not 0 < contract_id < 2**63:
        raise sso.ExternalError('Контракт или подробности недоступны.', status=404)
    with db.connection() as conn:
        row = conn.execute("SELECT data FROM records WHERE corporation_id=? AND module='contracts' AND record_id=?",
                           (corp_id, str(contract_id))).fetchone()
    try:
        item = json.loads(row['data']) if row else None
    except (TypeError, ValueError):
        item = None
    if (not isinstance(item, dict) or type(item.get('contract_id')) is not int or
            item['contract_id'] != contract_id or (kind == 'bids' and item.get('type') != 'auction')):
        raise sso.ExternalError('Контракт или подробности недоступны.', status=404)


def _collect(settings: Settings, corp_id: int, contract_id: int, kind: str, token: str):
    path = f'/corporations/{int(corp_id)}/contracts/{int(contract_id)}/{kind}'
    started = time.monotonic()
    cache_until, had_response = 0, False

    def get(params=None):
        nonlocal cache_until, had_response
        if time.monotonic() - started >= MAX_SECONDS:
            raise sso.ExternalError('Загрузка подробностей заняла слишком много времени.', retry_after=60)
        result, headers = sso.esi_get(settings, path, token, params)
        had_response = True
        cache_until = max(cache_until, cache_deadline(headers, time.time()))
        return result, headers

    try:
        result, headers = get({'page': 1} if kind == 'bids' else None)
        if not isinstance(result, list):
            raise sso.ExternalError('ESI вернул неполные подробности; прежние данные сохранены.')
        pages_header = _header(headers, 'X-Pages')
        if kind == 'bids' or pages_header is not None:
            try:
                pages = int(pages_header)
            except (TypeError, ValueError) as exc:
                raise sso.ExternalError('ESI не подтвердил число страниц; прежние данные сохранены.') from exc
            if pages == 0 and not result:
                return [], cache_until
            if not 1 <= pages <= MAX_PAGES or (kind == 'items' and pages != 1):
                raise sso.ExternalError('Число страниц ESI некорректно или превышает лимит.')
            deadline, modified = _page_cache_deadline(headers), _header(headers, 'Last-Modified')
            if pages > 1 and deadline is not None and deadline <= time.time() + min(30, 2 + 2 * pages):
                raise sso.ExternalError('Кеш ESI скоро обновится; прежние данные сохранены.', retry_after=60)
            for page in range(2, pages + 1):
                part, page_headers = get({'page': page})
                if not isinstance(part, list) or str(_header(page_headers, 'X-Pages')) != str(pages):
                    raise sso.ExternalError('Число страниц ESI изменилось; прежние данные сохранены.')
                page_modified = _header(page_headers, 'Last-Modified')
                if modified and page_modified and modified != page_modified:
                    raise sso.ExternalError('Страницы ESI относятся к разным снимкам.', retry_after=60)
                next_deadline = _page_cache_deadline(page_headers)
                if next_deadline is not None:
                    deadline = min(deadline, next_deadline) if deadline is not None else next_deadline
                if deadline is not None and deadline <= time.time():
                    raise sso.ExternalError('Кеш ESI изменился во время загрузки.', retry_after=60)
                result.extend(part)
                if len(result) > MAX_ITEMS:
                    raise sso.ExternalError('Ответ ESI слишком велик; прежние данные сохранены.')
        fields = (('record_id', int), ('type_id', int), ('quantity', int), ('is_singleton', bool), ('is_included', bool)) if kind == 'items' else (
                  ('bid_id', int), ('bidder_id', int), ('date_bid', str), ('amount', (int, float)))
        identity = 'record_id' if kind == 'items' else 'bid_id'
        ids = []
        if len(result) > MAX_ITEMS:
            raise sso.ExternalError('Ответ ESI слишком велик; прежние данные сохранены.')
        for item in result:
            if not isinstance(item, dict):
                raise sso.ExternalError('ESI вернул неполные подробности; прежние данные сохранены.')
            for field, expected in fields:
                types = expected if isinstance(expected, tuple) else (expected,)
                value = item.get(field)
                if type(value) not in types or (type(value) is float and not math.isfinite(value)):
                    raise sso.ExternalError('ESI вернул неполные подробности; прежние данные сохранены.')
            identifier = item[identity]
            if not 0 < identifier < 2**63:
                raise sso.ExternalError('ESI вернул некорректный идентификатор.')
            ids.append(identifier)
        if len(set(ids)) != len(ids):
            raise sso.ExternalError('Страницы ESI перекрываются; прежние данные сохранены.', retry_after=60)
        return result, cache_until
    except sso.ExternalError as exc:
        if had_response or exc.successful_response:
            exc.cache_until = max(exc.cache_until, cache_until, math.ceil(time.time()) + TTL)
        raise
    except Exception as exc:
        deadline = max(cache_until, math.ceil(time.time()) + TTL) if had_response else 0
        raise sso.ExternalError('Не удалось обработать подробности ESI.', cache_until=deadline) from exc


def _result(settings: Settings, row, *, status: str | None = None, error: str | None = None):
    return {'items': decrypt_json(settings, row['data_encrypted']) if row and row['data_encrypted'] and row['status'] != 'forbidden' else None,
            'status': status or (row['status'] if row else 'waiting'), 'last_success': row['last_success'] if row else None,
            'last_error': error or (row['last_error'] if row else None)}


def _failure(db: Database, corp_id: int, contract_id: int, kind: str, status: str,
             exc: sso.ExternalError, retry_source_after=None):
    now = int(time.time())
    delay = max(900, exc.retry_after, exc.cache_until - now, 86400 if exc.status == 404 else 0)
    with db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute("SELECT 1 FROM records WHERE corporation_id=? AND module='contracts' AND record_id=?",
                        (corp_id, str(contract_id))).fetchone():
            conn.execute('''INSERT INTO corporate_contract_details(corporation_id,contract_id,kind,status,last_attempt_at,next_allowed_at,last_error,retry_source_after)
                            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(corporation_id,contract_id,kind) DO UPDATE SET
                            status=CASE WHEN corporate_contract_details.status='forbidden' THEN 'forbidden' ELSE excluded.status END,
                            last_attempt_at=excluded.last_attempt_at,next_allowed_at=excluded.next_allowed_at,
                            last_error=excluded.last_error,retry_source_after=excluded.retry_source_after''',
                         (corp_id, contract_id, kind, status, now, now + delay, exc.message[:500], retry_source_after))
        if exc.status == 429:
            conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                         "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                         (str(now + delay),))


def load(db: Database, settings: Settings, corp_id: int, contract_id: int, kind: str) -> dict:
    require_parent(db, corp_id, contract_id, kind)
    lock = _lock(corp_id, 'corporate-contract-detail')
    if not lock.acquire(blocking=False):
        raise sso.ExternalError('Другие подробности уже загружаются; повторите позже.', status=429, retry_after=5)
    try:
        now = int(time.time())
        with db.connection() as conn:
            row = conn.execute('SELECT * FROM corporate_contract_details WHERE corporation_id=? AND contract_id=? AND kind=?',
                               (corp_id, contract_id, kind)).fetchone()
            cooldown = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
            throttle = conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'corp_contract_next:{corp_id}',)).fetchone()
            sources = conn.execute("SELECT character_id,scopes FROM sources WHERE corporation_id=? AND state='ready' ORDER BY updated_at DESC",
                                   (corp_id,)).fetchall()
        if row and row['next_allowed_at'] > now:
            return _result(settings, row)
        if (cooldown and int(cooldown['value']) > now) or (throttle and int(throttle['value']) > now):
            if row and row['data_encrypted'] and row['status'] != 'forbidden':
                return _result(settings, row, status='error', error='Обновление ожидает разрешённого запроса ESI.')
            raise sso.ExternalError('Подробности ожидают разрешённого запроса ESI.', status=429, retry_after=5)
        candidates = [r['character_id'] for r in sources if CONTRACTS_SCOPE in json.loads(r['scopes'])]
        if not candidates:
            exc = sso.ExternalError('Нет авторизованного источника для корпоративных контрактов.', retry_after=3600)
            _failure(db, corp_id, contract_id, kind, 'no_source', exc)
            if row and row['data_encrypted'] and row['status'] != 'forbidden':
                return _result(settings, row, status='no_source', error=exc.message)
            raise exc
        if row and row['retry_source_after'] in candidates:
            index = candidates.index(row['retry_source_after']) + 1
            candidates = candidates[index:] + candidates[:index]
        with db.connection() as conn:
            conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)', (f'corp_contract_next:{corp_id}', str(now + 5)))
        errors = []
        for source_id in candidates:
            try:
                with sso.source_lock(source_id):
                    with db.connection() as conn:
                        source = conn.execute('SELECT corporation_id,scopes,state FROM sources WHERE character_id=?', (source_id,)).fetchone()
                    if not source or source['state'] != 'ready' or source['corporation_id'] != corp_id or CONTRACTS_SCOPE not in json.loads(source['scopes']):
                        continue
                    token = sso.refresh_source(settings, db, source_id, CONTRACTS_SCOPE)
                    data, cache_until = _collect(settings, corp_id, contract_id, kind, token)
                    try:
                        encrypted = encrypt_json(settings, data)
                        with db.connection() as conn:
                            conn.execute('BEGIN IMMEDIATE')
                            if not conn.execute("SELECT 1 FROM records WHERE corporation_id=? AND module='contracts' AND record_id=?",
                                                (corp_id, str(contract_id))).fetchone():
                                raise sso.ExternalError('Контракт больше недоступен.', status=404)
                            conn.execute('''INSERT INTO corporate_contract_details(corporation_id,contract_id,kind,status,data_encrypted,last_success,last_attempt_at,next_allowed_at,last_error,retry_source_after)
                                            VALUES(?,?,?,'ok',?,?,?,?,NULL,NULL) ON CONFLICT(corporation_id,contract_id,kind) DO UPDATE SET
                                            status='ok',data_encrypted=excluded.data_encrypted,last_success=excluded.last_success,
                                            last_attempt_at=excluded.last_attempt_at,next_allowed_at=excluded.next_allowed_at,last_error=NULL,retry_source_after=NULL''',
                                         (corp_id, contract_id, kind, encrypted, now, now, max(math.ceil(time.time()) + TTL, cache_until)))
                    except Exception as exc:
                        raise sso.ExternalError('Не удалось сохранить подробности; прежние данные сохранены.',
                                                cache_until=max(cache_until, math.ceil(time.time()) + TTL)) from exc
                return {'items': data, 'status': 'ok', 'last_success': now, 'last_error': None}
            except sso.ExternalError as exc:
                errors.append((source_id, exc))
                if exc.status not in (401, 403) or exc.cache_until > time.time():
                    break
        if not errors:
            exc = sso.ExternalError('Источник изменился; повторите позднее.', retry_after=900)
            _failure(db, corp_id, contract_id, kind, 'no_source', exc)
            if row and row['data_encrypted'] and row['status'] != 'forbidden':
                return _result(settings, row, status='no_source', error=exc.message)
            raise exc
        source_id, exc = errors[-1]
        status = 'forbidden' if all(error.status in (401, 403) for _, error in errors) else 'error'
        _failure(db, corp_id, contract_id, kind, status, exc, source_id if exc.cache_until > time.time() else None)
        if row and row['data_encrypted'] and row['status'] != 'forbidden' and status != 'forbidden':
            return _result(settings, row, status='error', error=exc.message)
        raise exc
    finally:
        lock.release()
