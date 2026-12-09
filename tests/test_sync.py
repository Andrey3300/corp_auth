from __future__ import annotations

import json
import time

import httpx
import pytest
from cryptography.fernet import Fernet

from backend import sso, sync
from backend.constants import MEMBERS_SCOPE
from backend.db import dump
from tests.conftest import make_settings


def _corp_and_sources(app):
    now = int(time.time())
    with app.state.db.connection() as conn:
        conn.execute('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)', (1001, 'Test corp', 'TST', now))
        conn.execute('INSERT INTO users(id,created_at) VALUES(?,?)', ('owner', now))
        for char_id, stamp in [(101, now + 1), (102, now)]:
            conn.execute('INSERT INTO characters(id,user_id,name,corporation_id,created_at) VALUES(?,?,?,?,?)', (char_id, 'owner', f'Pilot {char_id}', 1001, now))
            encrypted = Fernet(app.state.settings.token_key.encode()).encrypt(f'refresh-{char_id}'.encode()).decode()
            conn.execute('INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,?,?)',
                         (char_id, 1001, encrypted, dump([MEMBERS_SCOPE]), 'ready', stamp))


def test_failed_or_partial_sync_does_not_delete_roster_or_duplicate_events(live_app):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    first = {'1': {'id': 1, 'name': 'Alice'}, '2': {'id': 2, 'name': 'Bob'}}
    sync.apply_snapshot(db, settings, 1001, 'members', 101, first)
    sync.apply_snapshot(db, settings, 1001, 'members', 101, first)
    with db.connection() as conn:
        assert conn.execute('SELECT COUNT(*) n FROM events').fetchone()['n'] == 0
    # Partial collection cannot remove Bob or create a false "left" event.
    sync.apply_snapshot(db, settings, 1001, 'members', 101, {'1': {'id': 1, 'name': ''}}, complete=False, warning='Неполно')
    with db.connection() as conn:
        rows = conn.execute('SELECT record_id,data FROM records WHERE module=? ORDER BY record_id', ('members',)).fetchall()
        assert [r['record_id'] for r in rows] == ['1', '2']
        assert json.loads(rows[0]['data'])['name'] == 'Alice'  # Failed name lookup retains last name.
        assert conn.execute('SELECT COUNT(*) n FROM events').fetchone()['n'] == 0
    second = {'1': {'id': 1, 'name': 'Alice'}, '3': {'id': 3, 'name': 'Carol'}}
    sync.apply_snapshot(db, settings, 1001, 'members', 102, second)
    sync.apply_snapshot(db, settings, 1001, 'members', 102, second)
    with db.connection() as conn:
        assert [(r['kind'], r['record_id']) for r in conn.execute('SELECT kind,record_id FROM events ORDER BY kind')] == [('joined', '3'), ('left', '2')]
        assert conn.execute('SELECT COUNT(*) n FROM records WHERE module=?', ('members',)).fetchone()['n'] == 2


def test_paginated_collection_checks_all_pages_and_rejects_unconfirmed_or_changing_count(live_app, monkeypatch):
    settings = live_app.state.settings
    def success(settings, path, token, params):
        page = params['page']
        return ([{'contract_id': page}], {'X-Pages': '2'})
    monkeypatch.setattr(sync, 'esi_get', success)
    assert len(sync._pages(settings, '/corporations/1001/contracts', 'token')) == 2
    monkeypatch.setattr(sync, 'esi_get', lambda *args: ([{'contract_id': 1}], {}))
    with pytest.raises(sso.ExternalError, match='страниц'):
        sync._pages(settings, '/corporations/1001/contracts', 'token')
    def changed(settings, path, token, params):
        return ([{'contract_id': params['page']}], {'X-Pages': '2' if params['page'] == 1 else '3'})
    monkeypatch.setattr(sync, 'esi_get', changed)
    with pytest.raises(sso.ExternalError, match='изменилось'):
        sync._pages(settings, '/corporations/1001/contracts', 'token')


def test_transactions_from_id_are_deduplicated_and_history_not_assumed(live_app, monkeypatch):
    def get(settings, path, token, params=None):
        if '/wallets/1/transactions' not in path:
            return [], {}
        cursor = (params or {}).get('from_id')
        if cursor is None:
            return [{'transaction_id': 4}, {'transaction_id': 3}], {}
        if cursor == 3:
            return [{'transaction_id': 3}, {'transaction_id': 2}], {}
        return [{'transaction_id': 2}], {}
    monkeypatch.setattr(sync, 'esi_get', get)
    records, complete, warning, cache_until = sync.collect(live_app.state.settings, 1001, 'transactions', 'token')
    assert set(records) == {'1:4', '1:3', '1:2'}
    assert complete and not warning
    def unending(settings, path, token, params=None):
        if '/wallets/1/transactions' not in path:
            return [], {}
        start = (params or {}).get('from_id', 100)
        return [{'transaction_id': start}, {'transaction_id': start - 1}], {}
    monkeypatch.setattr(sync, 'esi_get', unending)
    records, complete, warning, cache_until = sync.collect(live_app.state.settings, 1001, 'transactions', 'token')
    assert not complete and 'история может отсутствовать' in warning


def test_backup_source_cache_and_rate_limit_preserve_existing_snapshot(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    attempts = []
    monkeypatch.setattr(sync, 'refresh_source', lambda settings, db, char_id, scope: str(char_id))
    def collect(settings, corp, module, token):
        attempts.append(token)
        if token == '101':
            raise sso.ExternalError('Нет доступа', status=403)
        return {'7': {'id': 7, 'name': 'Reserve worked'}}, True, '', 0
    monkeypatch.setattr(sync, 'collect', collect)
    assert sync.sync_module(db, settings, 1001, 'members') == 'ok'
    assert attempts == ['101', '102']
    assert sync.sync_module(db, settings, 1001, 'members') == 'cached'
    assert attempts == ['101', '102']
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='members'").fetchone()
        assert state['source_character_id'] == 102
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=1001 AND module='members'")
    monkeypatch.setattr(sync, 'collect', lambda *args: (_ for _ in ()).throw(sso.ExternalError('Ограничение ESI', status=429, retry_after=600)))
    assert sync.sync_module(db, settings, 1001, 'members') == 'rate_limited'
    # The global cooldown prevents a manual retry or another module from hammering ESI.
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'rate_limited'
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) n FROM records WHERE corporation_id=1001 AND module='members'").fetchone()['n'] == 1
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='members'").fetchone()
        assert state['status'] == 'error' and state['last_success'] and state['next_allowed_at'] >= time.time() + 590


def test_revoked_refresh_token_marks_source_for_reauthorization(live_app, monkeypatch):
    _corp_and_sources(live_app)
    def reject(*args, **kwargs):
        raise sso.ExternalError('Rejected', status=400)
    monkeypatch.setattr(sso, 'request_json', reject)
    with pytest.raises(sso.ExternalError) as exc:
        sso.refresh_source(live_app.state.settings, live_app.state.db, 101, MEMBERS_SCOPE)
    assert exc.value.status == 401
    with live_app.state.db.connection() as conn:
        assert conn.execute('SELECT state FROM sources WHERE character_id=101').fetchone()['state'] == 'reauthorize'


def test_esi_read_only_whitelist_and_429(monkeypatch, live_app):
    calls = []
    def record(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return [], {}
    monkeypatch.setattr(sso, 'request_json', record)
    sso.esi_get(live_app.state.settings, '/corporations/1001/members', 'token')
    sso.esi_names(live_app.state.settings, [1, 2, 2])
    assert [(a, b.split('esi.evetech.net')[-1]) for a,b,_ in calls] == [('GET', '/corporations/1001/members'), ('POST', '/universe/names')]
    for path in ['/corporations/1001/members/1', '/ui/openwindow/newmail', '/corporations/1001/wallets/1/transfer', '/characters/1/../../ui']:
        with pytest.raises(sso.ExternalError):
            sso.esi_get(live_app.state.settings, path, 'token')
    assert len(calls) == 2


def test_discord_delivery_is_idempotent_and_uncertain_is_not_retried(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db = live_app.state.db
    settings = make_settings(live_app.state.settings.database_path, bot_token='bot-secret', channel_id='123')
    first = {'1': {'id': 1, 'name': 'Alice'}}
    sync.apply_snapshot(db, settings, 1001, 'members', 101, first)
    sync.apply_snapshot(db, settings, 1001, 'members', 101, {**first, '2': {'id': 2, 'name': 'Bob'}})
    calls = []
    def post(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(200, json={'id': 'message'})
    monkeypatch.setattr(httpx, 'post', post)
    sync.deliver_pending(db, settings)
    sync.deliver_pending(db, settings)
    assert len(calls) == 1
    assert calls[0][1]['json']['allowed_mentions'] == {'parse': []}
    with db.connection() as conn:
        assert conn.execute('SELECT delivery_state FROM events').fetchone()['delivery_state'] == 'sent'
    sync.apply_snapshot(db, settings, 1001, 'members', 101, first)
    def timeout(*args, **kwargs):
        calls.append(('timeout', {}))
        raise httpx.ReadTimeout('no response')
    monkeypatch.setattr(httpx, 'post', timeout)
    sync.deliver_pending(db, settings)
    sync.deliver_pending(db, settings)
    assert len(calls) == 2
    with db.connection() as conn:
        assert conn.execute('SELECT delivery_state FROM events ORDER BY id DESC').fetchone()['delivery_state'] == 'uncertain'


def test_upstream_cache_headers_never_shorten_local_poll_interval(live_app, monkeypatch):
    _corp_and_sources(live_app)
    monkeypatch.setattr(sync, 'esi_get', lambda *args: ([7], {'Cache-Control': 'public, max-age=7200'}))
    monkeypatch.setattr(sync, 'esi_names', lambda *args: {7: 'Pilot'})
    start = int(time.time())
    records, complete, warning, cache_until = sync.collect(live_app.state.settings, 1001, 'members', 'token')
    assert cache_until >= start + 7200
    sync.apply_snapshot(live_app.state.db, live_app.state.settings, 1001, 'members', 101, records, complete, warning, cache_until)
    with live_app.state.db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='members'").fetchone()
        assert state['next_allowed_at'] >= start + 7200


def test_esi_420_and_429_respect_backoff(live_app, monkeypatch):
    for status, header, value in [(429, 'Retry-After', '125'), (420, 'X-Esi-Error-Limit-Reset', '180')]:
        monkeypatch.setattr(httpx, 'request', lambda *args, **kwargs: httpx.Response(status, headers={header: value}))
        with pytest.raises(sso.ExternalError) as caught:
            sso.request_json('GET', 'https://esi.evetech.net/corporations/1')
        assert caught.value.status == 429 and caught.value.retry_after == int(value)


def test_paginated_snapshot_rejects_overlapping_records(live_app, monkeypatch):
    for module, key in [('contracts', 'contract_id'), ('citadels', 'structure_id'), ('pos', 'starbase_id')]:
        # Same page count does not prove completeness when cached pages overlap.
        monkeypatch.setattr(sync, 'esi_get', lambda *args: ([{key: 1}], {'X-Pages': '2'}))
        with pytest.raises(sso.ExternalError, match='перекрываются'):
            sync.collect(live_app.state.settings, 1001, module, 'token')


def test_paginated_snapshot_retries_if_cache_expires_before_last_page(live_app, monkeypatch):
    from types import SimpleNamespace

    now = [1000.0]
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: now[0]))
    calls = []
    def near_expiry(settings, path, token, params):
        calls.append(params['page'])
        return ([{'contract_id': 1}], {'X-Pages': '2', 'Cache-Control': 'public, max-age=5'})
    monkeypatch.setattr(sync, 'esi_get', near_expiry)
    with pytest.raises(sso.ExternalError, match='скоро обновится'):
        sync._pages(live_app.state.settings, '/corporations/1001/contracts', 'token')
    assert calls == [1]

    def expires_during_fetch(settings, path, token, params):
        if params['page'] == 1:
            return ([{'contract_id': 1}], {'X-Pages': '2', 'Cache-Control': 'max-age=10'})
        now[0] = 1011.0
        return ([{'contract_id': 2}], {'X-Pages': '2', 'Cache-Control': 'max-age=100'})
    monkeypatch.setattr(sync, 'esi_get', expires_during_fetch)
    with pytest.raises(sso.ExternalError, match='во время получения'):
        sync._pages(live_app.state.settings, '/corporations/1001/contracts', 'token')


def test_discord_rate_limit_keeps_unsent_event_and_pauses_all_senders(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db = live_app.state.db
    settings = make_settings(live_app.state.settings.database_path, bot_token='test-bot', channel_id='123')
    sync.apply_snapshot(db, settings, 1001, 'members', 101, {'1': {'id': 1, 'name': 'A'}})
    sync.apply_snapshot(db, settings, 1001, 'members', 101, {
        '1': {'id': 1, 'name': 'A'}, '2': {'id': 2, 'name': 'B'}, '3': {'id': 3, 'name': 'C'}})
    calls = []
    responses = [
        httpx.Response(429, json={'retry_after': 1.2}),
        httpx.Response(200, headers={'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset-After': '2.5'}),
        httpx.Response(200),
    ]
    def post(*args, **kwargs):
        calls.append(1)
        return responses.pop(0)
    monkeypatch.setattr(httpx, 'post', post)
    sync.deliver_pending(db, settings)
    sync.deliver_pending(db, settings)
    assert len(calls) == 1
    with db.connection() as conn:
        assert [row['delivery_state'] for row in conn.execute('SELECT delivery_state FROM events ORDER BY id')] == ['pending', 'pending']
        assert int(conn.execute("SELECT value FROM app_metadata WHERE key='discord_cooldown_until'").fetchone()['value']) > time.time()
    # The manual test button shares the same pause; it cannot bypass the queue.
    assert sync.test_discord(db, settings, 'test')[0] == 'rate_limited'
    assert len(calls) == 1
    with db.connection() as conn:
        conn.execute("UPDATE app_metadata SET value='0' WHERE key='discord_cooldown_until'")
    sync.deliver_pending(db, settings)
    sync.deliver_pending(db, settings)
    assert len(calls) == 2
    with db.connection() as conn:
        assert [row['delivery_state'] for row in conn.execute('SELECT delivery_state FROM events ORDER BY id')] == ['sent', 'pending']
        conn.execute("UPDATE app_metadata SET value='0' WHERE key='discord_cooldown_until'")
    sync.deliver_pending(db, settings)
    sync.deliver_pending(db, settings)
    assert len(calls) == 3
    with db.connection() as conn:
        assert [row['delivery_state'] for row in conn.execute('SELECT delivery_state FROM events ORDER BY id')] == ['sent', 'sent']


def test_discord_error_stops_queue_without_retrying_ambiguous_message(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db = live_app.state.db
    settings = make_settings(live_app.state.settings.database_path, bot_token='test-bot', channel_id='123')
    sync.apply_snapshot(db, settings, 1001, 'members', 101, {'1': {'id': 1, 'name': 'A'}})
    sync.apply_snapshot(db, settings, 1001, 'members', 101, {
        '1': {'id': 1, 'name': 'A'}, '2': {'id': 2, 'name': 'B'}, '3': {'id': 3, 'name': 'C'}})
    calls = []
    def unavailable(*args, **kwargs):
        calls.append(1)
        raise httpx.ReadTimeout('response lost')
    monkeypatch.setattr(httpx, 'post', unavailable)
    sync.deliver_pending(db, settings)
    sync.deliver_pending(db, settings)
    assert len(calls) == 1
    with db.connection() as conn:
        assert [row['delivery_state'] for row in conn.execute('SELECT delivery_state FROM events ORDER BY id')] == ['uncertain', 'pending']
        conn.execute("UPDATE app_metadata SET value='0' WHERE key='discord_cooldown_until'")
    monkeypatch.setattr(httpx, 'post', lambda *args, **kwargs: httpx.Response(200))
    sync.deliver_pending(db, settings)
    with db.connection() as conn:
        assert [row['delivery_state'] for row in conn.execute('SELECT delivery_state FROM events ORDER BY id')] == ['uncertain', 'sent']


def test_refresh_checks_owner_and_keeps_rotated_token(live_app, monkeypatch):
    from backend.security import digest

    _corp_and_sources(live_app)
    db = live_app.state.db
    with db.connection() as conn:
        conn.execute('UPDATE characters SET owner_hash=? WHERE id=101', (digest('original-owner'),))
    monkeypatch.setattr(sso, 'request_json', lambda *args, **kwargs: ({'access_token': 'access', 'refresh_token': 'rotated'}, {}))
    monkeypatch.setattr(sso, 'validate_access_token', lambda *args: {'character_id': 101, 'owner_hash': digest('original-owner'), 'scopes': [MEMBERS_SCOPE]})
    assert sso.refresh_source(live_app.state.settings, db, 101, MEMBERS_SCOPE) == 'access'
    with db.connection() as conn:
        encrypted = conn.execute('SELECT refresh_token_encrypted FROM sources WHERE character_id=101').fetchone()['refresh_token_encrypted']
        assert Fernet(live_app.state.settings.token_key.encode()).decrypt(encrypted.encode()).decode() == 'rotated'
        conn.execute("INSERT INTO sessions(id_hash,user_id,expires_at) VALUES('session','owner',?)", (int(time.time()) + 3600,))
    monkeypatch.setattr(sso, 'validate_access_token', lambda *args: {'character_id': 101, 'owner_hash': digest('different-owner'), 'scopes': [MEMBERS_SCOPE]})
    with pytest.raises(sso.OwnerMismatch):
        sso.refresh_source(live_app.state.settings, db, 101, MEMBERS_SCOPE)
    with db.connection() as conn:
        assert conn.execute('SELECT state FROM sources WHERE character_id=101').fetchone()['state'] == 'reauthorize'
        assert conn.execute("SELECT COUNT(*) n FROM sessions WHERE user_id='owner'").fetchone()['n'] == 0
        assert conn.execute("SELECT 1 FROM audit_log WHERE action='character.owner_mismatch'").fetchone()


def test_rotated_refresh_survives_temporary_jwt_validation_failure(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db = live_app.state.db
    settings = live_app.state.settings
    monkeypatch.setattr(sso, 'request_json', lambda *args, **kwargs: ({'access_token': 'access', 'refresh_token': 'rotated-before-jwks-error'}, {}))
    def no_keys(*args):
        raise sso.ExternalError('JWKS temporarily unavailable')
    monkeypatch.setattr(sso, 'validate_access_token', no_keys)
    with pytest.raises(sso.ExternalError, match='JWKS'):
        sso.refresh_source(settings, db, 101, MEMBERS_SCOPE)
    with db.connection() as conn:
        row = conn.execute('SELECT refresh_token_encrypted,state FROM sources WHERE character_id=101').fetchone()
        assert row['state'] == 'ready'
        assert Fernet(settings.token_key.encode()).decrypt(row['refresh_token_encrypted'].encode()).decode() == 'rotated-before-jwks-error'


@pytest.mark.parametrize('module,payload', [
    ('members', [1]),
    ('wallets', [{'division': 1, 'balance': 5.0}]),
    ('transactions', [{'transaction_id': 1}]),
])
def test_single_response_never_counts_unexpected_additional_pages_as_complete(live_app, monkeypatch, module, payload):
    monkeypatch.setattr(sync, 'esi_get', lambda *_args, **_kwargs: (payload, {'x-pages': '2'}))
    monkeypatch.setattr(sync, 'esi_names', lambda *_: pytest.fail('partial data must not trigger a names lookup'))
    with pytest.raises(sso.ExternalError) as caught:
        sync.collect(live_app.state.settings, 1001, module, 'token')
    assert caught.value.cache_until >= int(time.time()) + sync.MODULE_TTL[module] - 2


def test_nonpaginated_pos_detail_must_not_hide_additional_pages(live_app, monkeypatch):
    def get(_settings, path, _token, _params=None):
        if path.endswith('/starbases'):
            return [{'starbase_id': 17, 'system_id': 42, 'type_id': 1}], {'X-Pages': '1'}
        return {'fuels': []}, {'X-Pages': '2'}
    monkeypatch.setattr(sync, 'esi_get', get)
    monkeypatch.setattr(sync, 'esi_names', lambda *_: {})
    with pytest.raises(sso.ExternalError, match='Неполные данные POS'):
        sync.collect(live_app.state.settings, 1001, 'pos', 'token')


def test_paginated_corporate_snapshots_reject_changed_last_modified(live_app, monkeypatch):
    def changed(_settings, _path, _token, params):
        page = params['page']
        return [{'contract_id': page}], {'x-pages': '2', 'last-modified': f'cache-version-{page}'}
    monkeypatch.setattr(sync, 'esi_get', changed)
    with pytest.raises(sso.ExternalError, match='разным снимкам'):
        sync.collect(live_app.state.settings, 1001, 'contracts', 'token')
