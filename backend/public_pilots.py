"""On-demand public ESI biography and corporation history for visible pilots.

These endpoints have no personal scope, but site identity ACLs are still
checked by the HTTP layer before and after every call. Cached results are
separate from private consent, encrypted, and never count as current membership.
"""
from __future__ import annotations

import math
import time

from . import sso
from .cache import cache_deadline, single_page_response
from .config import Settings
from .db import Database
from .pilot_sync import MAX_ITEMS, decrypt_json, encrypt_json

PUBLIC_TTL = 86400
PUBLIC_KINDS = {'biography': '', 'corporation_history': '/corporationhistory'}
MAX_NAME_IDS = 250


def _positive_id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def _validate(kind: str, data):
    if kind == 'biography':
        valid = (isinstance(data, dict) and isinstance(data.get('name'), str) and bool(data['name']) and
                 isinstance(data.get('birthday'), str) and bool(data['birthday']) and
                 data.get('gender') in ('male', 'female') and
                 all(_positive_id(data.get(field)) for field in ('corporation_id', 'bloodline_id', 'race_id')) and
                 type(data.get('achievement_score')) is int and data['achievement_score'] >= 0)
        if valid:
            return dict(data)
    elif kind == 'corporation_history':
        if isinstance(data, list) and len(data) <= MAX_ITEMS:
            ids = set()
            valid = True
            for row in data:
                if (not isinstance(row, dict) or not _positive_id(row.get('corporation_id')) or
                        not _positive_id(row.get('record_id')) or not isinstance(row.get('start_date'), str) or
                        not row['start_date'] or row['record_id'] in ids):
                    valid = False
                    break
                ids.add(row['record_id'])
            if valid:
                return [dict(row) for row in data]
    raise sso.ExternalError('ESI вернул неполные публичные сведения; прежние данные сохранены.', successful_response=True)


def _response(settings: Settings, row, *, error: str | None = None):
    return {'items': decrypt_json(settings, row['data_encrypted']),
            'status': 'error' if error else row['status'], 'last_success': row['last_success'],
            'last_error': error or row['last_error']}


def load(db: Database, settings: Settings, character_id: int, kind: str) -> dict:
    """Read or refresh one whitelisted public snapshot. Character lock required."""
    if kind not in PUBLIC_KINDS:
        raise sso.ExternalError('Раздел не найден.', status=404)
    now = int(time.time())
    with db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM pilot_public_cache WHERE character_id=? AND kind=?', (character_id, kind)).fetchone()
        cooldown = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
        throttle = conn.execute("SELECT value FROM app_metadata WHERE key='pilot_public_next'").fetchone()
        paused = bool((cooldown and int(cooldown['value']) > now) or (throttle and int(throttle['value']) > now))
        not_due = bool(row and row['next_allowed_at'] > now)
        if paused or not_due:
            if row and row['data_encrypted'] and row['status'] != 'forbidden':
                warning = 'Обновление ожидает разрешённого запроса ESI.' if paused and not not_due else None
                return _response(settings, row, error=warning)
            raise sso.ExternalError('Публичные сведения ожидают разрешённого запроса ESI.', status=429, retry_after=60)
        # The throttle is global, not per browser/session. It prevents multiple
        # simultaneous visitors from enumerating identities through this route.
        conn.execute("INSERT OR REPLACE INTO app_metadata(key,value) VALUES('pilot_public_next',?)", (str(now + 2),))
    try:
        data, headers = sso.esi_get(settings, f'/characters/{character_id}' + PUBLIC_KINDS[kind])
        cache_until = max(math.ceil(time.time()) + PUBLIC_TTL, cache_deadline(headers, time.time()))
        try:
            if not single_page_response(headers, data):
                raise sso.ExternalError('ESI вернул неполные публичные сведения; прежние данные сохранены.', successful_response=True)
            data = _validate(kind, data)
        except sso.ExternalError as exc:
            exc.cache_until = cache_until
            raise
        ids = ([data['corporation_id']] + ([data['alliance_id']] if _positive_id(data.get('alliance_id')) else [])
               if kind == 'biography' else [item['corporation_id'] for item in data])
        ids = list(dict.fromkeys(ids))[:MAX_NAME_IDS]
        try:
            names = sso.esi_names(settings, ids)
        except sso.ExternalError as exc:
            names = {}
            if exc.status == 429:
                with db.connection() as conn:
                    conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                                 "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                                 (str(int(time.time()) + max(60, exc.retry_after)),))
        if kind == 'biography':
            if names.get(data['corporation_id']):
                data['corporation_name'] = names[data['corporation_id']]
            if names.get(data.get('alliance_id')):
                data['alliance_name'] = names[data['alliance_id']]
        else:
            for item in data:
                if names.get(item['corporation_id']):
                    item['corporation_name'] = names[item['corporation_id']]
        try:
            encrypted = encrypt_json(settings, data)
            with db.connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                # A roster refresh may have removed this identity during the
                # network request. Don't recreate an orphaned public cache.
                known = conn.execute("SELECT 1 FROM characters WHERE id=? UNION ALL "
                                     "SELECT 1 FROM records WHERE module='members' AND record_id=? LIMIT 1",
                                     (character_id, str(character_id))).fetchone()
                if not known:
                    return {'items': data, 'status': 'ok', 'last_success': now, 'last_error': None}
                conn.execute('''INSERT INTO pilot_public_cache(character_id,kind,data_encrypted,status,last_success,last_attempt_at,next_allowed_at,last_error)
                                VALUES(?,?,?,'ok',?,?,?,NULL) ON CONFLICT(character_id,kind) DO UPDATE SET
                                data_encrypted=excluded.data_encrypted,status='ok',last_success=excluded.last_success,
                                last_attempt_at=excluded.last_attempt_at,next_allowed_at=excluded.next_allowed_at,last_error=NULL''',
                             (character_id, kind, encrypted, now, now, cache_until))
        except Exception as exc:
            raise sso.ExternalError('Не удалось сохранить публичные сведения; прежние данные сохранены.',
                                    cache_until=cache_until, successful_response=True) from exc
        return {'items': data, 'status': 'ok', 'last_success': now, 'last_error': None}
    except sso.ExternalError as exc:
        delay = max(900, exc.retry_after, exc.cache_until - int(time.time()),
                    PUBLIC_TTL if exc.status == 404 or exc.successful_response else 0)
        status = 'forbidden' if exc.status in (401, 403) else 'error'
        with db.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            known = conn.execute("SELECT 1 FROM characters WHERE id=? UNION ALL "
                                 "SELECT 1 FROM records WHERE module='members' AND record_id=? LIMIT 1",
                                 (character_id, str(character_id))).fetchone()
            if known:
                # The roster can disappear even on an upstream failure. Do not
                # recreate an orphaned cache or error row after roster cleanup.
                conn.execute('''INSERT INTO pilot_public_cache(character_id,kind,status,last_attempt_at,next_allowed_at,last_error)
                                VALUES(?,?,?,?,?,?) ON CONFLICT(character_id,kind) DO UPDATE SET
                                status=CASE WHEN pilot_public_cache.status='forbidden' THEN 'forbidden' ELSE excluded.status END,
                                last_attempt_at=excluded.last_attempt_at,next_allowed_at=excluded.next_allowed_at,last_error=excluded.last_error''',
                             (character_id, kind, status, now, now + delay, exc.message[:500]))
            if exc.status == 429:
                conn.execute("INSERT INTO app_metadata(key,value) VALUES('esi_cooldown_until',?) "
                             "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",
                             (str(now + delay),))
        # A subsequent temporary error must never reveal data hidden by a
        # previous 401/403. On transient failure, show an explicitly stale cache.
        if row and row['data_encrypted'] and row['status'] != 'forbidden' and status != 'forbidden':
            return _response(settings, row, error=exc.message)
        raise
