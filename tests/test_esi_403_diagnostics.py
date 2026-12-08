from __future__ import annotations

import json
import sqlite3
import time
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from backend import sso, sync
from backend.constants import ESI_COMPATIBILITY_DATE, POS_SCOPE, STRUCTURES_SCOPE
from backend.db import Database, SCHEMA, dump
from backend.security import digest
from tests.conftest import make_settings, switch_session
from tests.test_sync import _corp_and_sources


ROLE_MESSAGE = 'Character does not have required role(s)'
SECRET = 'sensitive-token-and-url-should-not-appear'


@pytest.mark.parametrize(('response', 'recognized'), [
    (httpx.Response(403, json={'error': ROLE_MESSAGE}), 'отсутствие требуемой роли'),
    (httpx.Response(403, json={'error': ROLE_MESSAGE}, headers={'Content-Type': 'APPLICATION/JSON; charset=utf-8'}), 'отсутствие требуемой роли'),
    (httpx.Response(403, json={'error': SECRET, 'sso_status': 401}), 'sso_status=401'),
    (httpx.Response(403, json={'error': 'unexpected end of JSON input', 'sso_status': 502}), 'sso_status=502'),
    (httpx.Response(403, json={'error': ROLE_MESSAGE + ' ' + SECRET}), 'не распознан'),
    (httpx.Response(403, json={'error': SECRET, 'sso_status': '401'}), 'не распознан'),
    (httpx.Response(403, json={'error': SECRET, 'sso_status': True}), 'не распознан'),
    (httpx.Response(403, json={'error': SECRET, 'sso_status': 600}), 'не распознан'),
    (httpx.Response(403, json={'error': SECRET, 'sso_status': -1}), 'не распознан'),
    (httpx.Response(403, json=[{'error': ROLE_MESSAGE}]), 'не распознан'),
    (httpx.Response(403, text='{"error":"' + ROLE_MESSAGE + '","token":"' + SECRET + '"}',
                    headers={'Content-Type': 'text/html'}), 'не распознан'),
    (httpx.Response(403, content=b'{' + b'[' * 1200 + b']' * 1200 + b'}',
                    headers={'Content-Type': 'application/json'}), 'не распознан'),
    (httpx.Response(403, json={'error': ROLE_MESSAGE, 'details': SECRET * 300}), 'не распознан'),
])
def test_only_bounded_allowlisted_response_clues_are_used(live_app, monkeypatch, response, recognized):
    monkeypatch.setattr(httpx, 'request', lambda *args, **kwargs: response)
    with pytest.raises(sso.ExternalError) as caught:
        sso.esi_get(live_app.state.settings, '/corporations/1001/structures', SECRET, {'page': 1})
    assert caught.value.http_status == 403
    assert recognized in caught.value.message
    assert SECRET not in caught.value.message
    assert 'unexpected end of JSON input' not in caught.value.message
    assert 'https://' not in caught.value.message


def test_403_clues_are_not_inferred_for_sso_public_requests_or_401(live_app, monkeypatch):
    response = httpx.Response(403, json={'error': ROLE_MESSAGE, 'sso_status': 401})
    monkeypatch.setattr(httpx, 'request', lambda *args, **kwargs: response)
    calls = [
        lambda: sso.request_json('POST', sso.SSO_BASE + '/v2/oauth/token'),
        lambda: sso.esi_get(live_app.state.settings, '/characters/101'),
    ]
    for call in calls:
        with pytest.raises(sso.ExternalError) as caught:
            call()
        assert caught.value.http_status == 403
        assert 'отсутствие требуемой роли' not in caught.value.message
        assert 'sso_status' not in caught.value.message
        assert 'не распознан' not in caught.value.message
    monkeypatch.setattr(httpx, 'request', lambda *args, **kwargs: httpx.Response(401, json={'error': ROLE_MESSAGE, 'sso_status': 401}))
    with pytest.raises(sso.ExternalError) as caught:
        sso.esi_get(live_app.state.settings, '/corporations/1001/structures', SECRET)
    assert caught.value.http_status == 401 and 'sso_status' not in caught.value.message


def test_sso_403_is_not_presented_as_verified_scope_or_esi_role_error(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db = live_app.state.db
    with db.connection() as conn:
        conn.execute('DELETE FROM sources WHERE character_id=102')
        conn.execute('UPDATE sources SET scopes=?', (dump([POS_SCOPE]),))
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: 1234000))
    monkeypatch.setattr(httpx, 'request', lambda *args, **kwargs: httpx.Response(
        403, json={'error': ROLE_MESSAGE, 'sso_status': 401, 'details': SECRET}))
    assert sync.sync_module(db, live_app.state.settings, 1001, 'pos') == 'error'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='pos'").fetchone()
        assert 'Проверка или обновление авторизации' in state['last_error'] and 'HTTP 403' in state['last_error']
        assert 'отсутствие требуемой роли' not in state['last_error']
        assert 'scope токена прошли локальную проверку' not in state['last_error']
        assert 'sso_status' not in state['last_error'] and SECRET not in state['last_error']
        assert state['last_attempt_at'] == 1234000 == state['last_error_at']


def test_legacy_error_migration_does_not_invent_dates_or_change_the_cooldown(tmp_path, monkeypatch):
    path = tmp_path / 'legacy.sqlite3'
    new_columns = ('    -- These cannot be reconstructed for errors stored by older versions.\n'
                   '    last_attempt_at INTEGER,\n    last_error_at INTEGER,\n')
    assert new_columns in SCHEMA
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA.replace(new_columns, ''))
        conn.execute("INSERT INTO corporations(id,name,ticker,created_at) VALUES(1001,'Old Corp','OLD',1)")
        conn.execute("INSERT INTO sync_states(corporation_id,module,status,next_allowed_at,last_error,retry_source_after) "
                     "VALUES(1001,'pos','error',9999999,'HTTP 403: saved before upgrade',101)")
        conn.execute("INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(1001,'pos','17',?,42)",
                     (dump({'starbase_id': 17}),))
    db = Database(str(path))
    db.initialize()
    db.initialize()
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='pos'").fetchone()
        assert state['last_attempt_at'] is None and state['last_error_at'] is None
        assert state['status'] == 'error' and state['next_allowed_at'] == 9999999
        assert state['last_error'] == 'HTTP 403: saved before upgrade' and state['retry_source_after'] == 101
        assert json.loads(conn.execute("SELECT data FROM records WHERE record_id='17'").fetchone()['data']) == {'starbase_id': 17}
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: 1000))
    assert sync.sync_module(db, make_settings(path), 1001, 'pos') == 'cached'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='pos'").fetchone()
        assert state['last_attempt_at'] is None and state['last_error_at'] is None
        assert state['next_allowed_at'] == 9999999


def test_signed_source_403_records_safe_time_and_preserves_snapshot_then_recovers(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk.update({'kid': 'test-signing-key', 'alg': 'RS256', 'use': 'sig'})
    monkeypatch.setattr(sso, 'get_jwks', lambda force=False: [jwk])
    token = jwt.encode({'sub': 'CHARACTER:EVE:101', 'iss': 'https://login.eveonline.com',
                        'aud': ['EVE Online', settings.client_id], 'exp': int(time.time()) + 300,
                        'owner': 'test-owner', 'scp': [STRUCTURES_SCOPE, POS_SCOPE]},
                       key, algorithm='RS256', headers={'kid': 'test-signing-key'})
    with db.connection() as conn:
        conn.execute('DELETE FROM sources WHERE character_id=102')
        conn.execute('UPDATE sources SET scopes=? WHERE character_id=101', (dump([STRUCTURES_SCOPE, POS_SCOPE]),))
        conn.execute('UPDATE characters SET owner_hash=? WHERE id=101', (digest('test-owner'),))
        conn.execute("INSERT INTO corporation_access(user_id,corporation_id,permission) VALUES('owner',1001,'structures')")
    clock = [1_000_000]
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: clock[0]))
    sync.apply_snapshot(db, settings, 1001, 'citadels', 101, {'17': {'structure_id': 17, 'name': 'Test'}})
    with db.connection() as conn:
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE module='citadels'")
    clock[0] += 1000
    requests = []
    succeed = [False]

    def request(method, url, **kwargs):
        requests.append((method, url))
        if url == sso.SSO_BASE + '/v2/oauth/token':
            assert kwargs['data']['grant_type'] == 'refresh_token'
            return httpx.Response(200, json={'access_token': token})
        assert method == 'GET' and url in (sso.ESI_BASE + '/corporations/1001/structures', sso.ESI_BASE + '/corporations/1001/starbases')
        assert kwargs['headers']['Authorization'] == 'Bearer ' + token
        assert kwargs['headers']['X-Compatibility-Date'] == ESI_COMPATIBILITY_DATE
        assert kwargs['params'] == {'page': 1}
        if succeed[0]:
            return httpx.Response(200, json=[], headers={'X-Pages': '1'})
        # Only these two bounded clues may escape; arbitrary body/detail values must not.
        return httpx.Response(403, json={'error': ROLE_MESSAGE, 'sso_status': 401,
                                         'details': [{'value': SECRET + token}]})

    monkeypatch.setattr(httpx, 'request', request)
    assert sync.sync_module(db, settings, 1001, 'citadels') == 'error'
    assert sync.sync_module(db, settings, 1001, 'pos') == 'error'
    with db.connection() as conn:
        upwell = conn.execute("SELECT * FROM sync_states WHERE module='citadels'").fetchone()
        pos = conn.execute("SELECT * FROM sync_states WHERE module='pos'").fetchone()
        for state in (upwell, pos):
            assert state['status'] == 'error' and state['last_attempt_at'] == clock[0] == state['last_error_at']
            assert state['next_allowed_at'] == clock[0] + 900
            assert 'HTTP 403' in state['last_error'] and 'отсутствие требуемой роли' in state['last_error']
            assert 'sso_status=401' in state['last_error']
            assert 'scope токена прошли локальную проверку' in state['last_error']
            assert 'роль и членство она не подтверждает' in state['last_error']
            assert SECRET not in state['last_error'] and token not in state['last_error']
        assert 'Запрос списка POS' in pos['last_error'] and pos['last_success'] is None
        assert upwell['last_success'] == 1_000_000 and upwell['last_snapshot_count'] == 1 and upwell['complete']
        assert conn.execute("SELECT COUNT(*) n FROM records WHERE module='citadels'").fetchone()['n'] == 1
    with TestClient(live_app, base_url='https://example.test') as client:
        switch_session(client, live_app, 'owner')
        response = client.get('/api/corporations/1001/records/citadels')
        assert response.status_code == 200
        assert response.json()['state']['last_error_at'] == clock[0]
        assert response.json()['items'][0]['structure_id'] == 17
        assert SECRET not in response.text and token not in response.text
        pos_response = client.get('/api/corporations/1001/records/pos')
        assert pos_response.json()['state']['last_error_at'] == clock[0]
        assert pos_response.json()['items'] == [] and pos_response.json()['state']['last_success'] is None
        overview = client.get('/api/corporations/1001/overview')
        assert SECRET not in overview.text and token not in overview.text
        assert client.get('/api/corporations/1001/records/wallets').status_code == 403
    # A button/restart does not make a fresh request while the existing cooldown applies.
    before = list(requests)
    clock[0] += 10
    db.initialize()
    assert sync.sync_module(db, settings, 1001, 'citadels') == 'cached'
    assert requests == before
    with db.connection() as conn:
        assert conn.execute("SELECT last_error_at FROM sync_states WHERE module='citadels'").fetchone()['last_error_at'] == 1_001_000
    # Once eligible, a real complete empty result replaces the old snapshot and clears the error.
    clock[0] = 1_001_900
    succeed[0] = True
    assert sync.sync_module(db, settings, 1001, 'citadels') == 'ok'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='citadels'").fetchone()
        assert state['last_attempt_at'] == clock[0] == state['last_success']
        assert state['last_error'] is None and state['last_error_at'] is None and state['last_snapshot_count'] == 0
        assert conn.execute("SELECT COUNT(*) n FROM records WHERE module='citadels'").fetchone()['n'] == 0


def test_fallback_error_identifies_last_source_and_keeps_last_success_distinct(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    with db.connection() as conn:
        conn.execute('UPDATE sources SET scopes=?', (dump([STRUCTURES_SCOPE]),))
    clock = [2_000_000]
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: clock[0]))
    sync.apply_snapshot(db, settings, 1001, 'citadels', 101, {'1': {'structure_id': 1}})
    with db.connection() as conn:
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE module='citadels'")
    clock[0] += 100
    start = clock[0]
    attempts = []
    backup_recovers = [False]
    monkeypatch.setattr(sync, 'refresh_source', lambda settings, db, char_id, scope: str(char_id))

    def collect(settings, corp_id, module, token):
        attempts.append(token)
        clock[0] += 5
        if token == '102' and backup_recovers[0]:
            return {'2': {'structure_id': 2}}, True, '', 0
        raise sso.ExternalError('Отказ ESI.', status=403, http_status=403)

    monkeypatch.setattr(sync, 'collect', collect)
    assert sync.sync_module(db, settings, 1001, 'citadels') == 'error'
    assert attempts == ['101', '102']
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='citadels'").fetchone()
        assert state['source_character_id'] == 101 and state['last_success'] == 2_000_000
        assert 'источник #102, HTTP 403' in state['last_error']
        assert state['last_attempt_at'] == start and state['last_error_at'] == start + 10
        assert state['retry_source_after'] is None and state['last_snapshot_count'] == 1
        assert conn.execute("SELECT record_id FROM records WHERE module='citadels'").fetchone()['record_id'] == '1'
        deadline = state['next_allowed_at']
    db.initialize()
    clock[0] = deadline - 1
    assert sync.sync_module(db, settings, 1001, 'citadels') == 'cached'
    assert attempts == ['101', '102']
    clock[0], backup_recovers[0] = deadline, True
    assert sync.sync_module(db, settings, 1001, 'citadels') == 'ok'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='citadels'").fetchone()
        assert state['source_character_id'] == 102 and state['last_error_at'] is None
        assert state['last_attempt_at'] == deadline and state['last_success'] == deadline + 10
        assert conn.execute("SELECT record_id FROM records WHERE module='citadels'").fetchone()['record_id'] == '2'


def test_pos_detail_403_keeps_list_cache_and_defers_backup(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    with db.connection() as conn:
        conn.execute('UPDATE sources SET scopes=?', (dump([POS_SCOPE]),))
    clock = [3_000_000]
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(sync, 'refresh_source', lambda settings, db, char_id, scope: str(char_id))
    monkeypatch.setattr(sync, 'esi_names', lambda *args: {})
    sync.apply_snapshot(db, settings, 1001, 'pos', 101, {'9': {'starbase_id': 9}})
    with db.connection() as conn:
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE module='pos'")
    clock[0] += 100
    calls = []

    def request(method, url, **kwargs):
        token = kwargs['headers']['Authorization'].removeprefix('Bearer ')
        calls.append((token, url))
        if url.endswith('/starbases'):
            if token == '101':
                return httpx.Response(200, json=[{'starbase_id': 17, 'system_id': 42, 'type_id': 1}],
                                      headers={'X-Pages': '1', 'Cache-Control': 'max-age=7200'})
            return httpx.Response(200, json=[], headers={'X-Pages': '1'})
        assert url.endswith('/starbases/17') and kwargs['params'] == {'system_id': 42}
        return httpx.Response(403, json={'error': ROLE_MESSAGE, 'details': SECRET})

    monkeypatch.setattr(httpx, 'request', request)
    assert sync.sync_module(db, settings, 1001, 'pos') == 'error'
    assert len(calls) == 2 and all(token == '101' for token, _ in calls)
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='pos'").fetchone()
        assert state['last_attempt_at'] == clock[0] == state['last_error_at']
        assert 'Запрос деталей POS' in state['last_error'] and 'отсутствие требуемой роли' in state['last_error']
        assert 'Резервный источник' in state['last_error'] and SECRET not in state['last_error']
        assert state['retry_source_after'] == 101 and state['next_allowed_at'] >= clock[0] + 7200
        assert state['last_snapshot_count'] == 1
        assert conn.execute("SELECT record_id FROM records WHERE module='pos'").fetchone()['record_id'] == '9'
        deadline = state['next_allowed_at']
    db.initialize()
    clock[0] = deadline - 1
    assert sync.sync_module(db, settings, 1001, 'pos') == 'cached'
    assert len(calls) == 2
    clock[0] = deadline
    assert sync.sync_module(db, settings, 1001, 'pos') == 'ok'
    assert calls[-1][0] == '102' and calls[-1][1].endswith('/starbases')
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='pos'").fetchone()
        assert state['last_error_at'] is None and state['last_snapshot_count'] == 0
        assert state['source_character_id'] == 102 and state['retry_source_after'] is None
        assert conn.execute("SELECT COUNT(*) n FROM records WHERE module='pos'").fetchone()['n'] == 0


def test_missing_source_records_local_error_time_without_claiming_an_esi_attempt(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db = live_app.state.db
    with db.connection() as conn:
        conn.execute('DELETE FROM sources')
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: 1234567))
    monkeypatch.setattr(httpx, 'request', lambda *args, **kwargs: pytest.fail('no ESI request should be made'))
    assert sync.sync_module(db, live_app.state.settings, 1001, 'pos') == 'no_source'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE module='pos'").fetchone()
        assert state['last_attempt_at'] is None and state['last_error_at'] == 1234567
        assert state['status'] == 'no_source' and 'HTTP' not in state['last_error']
