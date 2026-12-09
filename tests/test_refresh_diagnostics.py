from __future__ import annotations

import json
import math
import sqlite3
from types import SimpleNamespace

import httpx
import pyotp
from fastapi.testclient import TestClient

from backend import cache, sso, sync
from backend.constants import CONTRACTS_SCOPE, POS_SCOPE, STRUCTURES_SCOPE
from backend.db import Database, SCHEMA, dump
from tests.conftest import csrf, switch_session
from tests.test_security import _callback, _mock_sso, _start, _user
from tests.test_sync import _corp_and_sources


def test_contract_snapshot_count_distinguishes_empty_esi_from_retained_archive(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    with db.connection() as conn:
        conn.execute('UPDATE sources SET scopes=?', (dump([CONTRACTS_SCOPE]),))
    monkeypatch.setattr(sync, 'refresh_source', lambda *args: 'private-test-access-token')
    pages = [[{'contract_id': 7, 'status': 'finished'}, {'contract_id': 8, 'status': 'in_progress'}], []]

    def get(settings, path, token, params):
        assert path == '/corporations/1001/contracts' and params == {'page': 1}
        return pages.pop(0), {'X-Pages': '1'}

    monkeypatch.setattr(sync, 'esi_get', get)
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'ok'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='contracts'").fetchone()
        assert state['last_snapshot_count'] == 2
        assert state['next_allowed_at'] >= state['last_success'] + 900
    # Both a manual request and the worker go through the same cooldown.
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'cached'
    assert len(pages) == 1
    with db.connection() as conn:
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=1001 AND module='contracts'")
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'ok'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='contracts'").fetchone()
        rows = conn.execute("SELECT data FROM records WHERE corporation_id=1001 AND module='contracts'").fetchall()
        assert state['last_snapshot_count'] == 0 and state['last_success']
        assert len(rows) == 2 and all(json.loads(row['data'])['_archived'] for row in rows)
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=1001 AND module='contracts'")

    # A malformed or incomplete reply is an error, never a new zero-row success.
    monkeypatch.setattr(sync, 'esi_get', lambda *args: ([{'contract_id': 9}], {}))
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'error'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='contracts'").fetchone()
        assert state['status'] == 'error' and state['last_snapshot_count'] == 0
        assert 'число страниц' in state['last_error']
        assert conn.execute("SELECT COUNT(*) n FROM records WHERE corporation_id=1001 AND module='contracts'").fetchone()['n'] == 2


def test_legacy_database_migrates_without_guessing_old_snapshot_count(tmp_path):
    path = tmp_path / 'old.sqlite3'
    old_columns = ('    -- Number in the last accepted snapshot; NULL for pre-migration history.\n    last_snapshot_count INTEGER,\n'
                   '    -- After a partial cached attempt, resume with a different source if possible.\n    retry_source_after INTEGER,\n')
    assert old_columns in SCHEMA
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA.replace(old_columns, ''))
        conn.execute("INSERT INTO corporations(id,name,ticker,created_at) VALUES(1001,'Old corp','OLD',1)")
        conn.execute("INSERT INTO sync_states(corporation_id,module,status,last_success,revision) VALUES(1001,'contracts','ok',123,4)")
        conn.execute("INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(1001,'contracts','7',?,123)",
                     (dump({'contract_id': 7}),))
    db = Database(str(path))
    db.initialize()
    db.initialize()  # The migration is safe on subsequent starts.
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='contracts'").fetchone()
        assert state['last_snapshot_count'] is None and state['retry_source_after'] is None
        assert state['status'] == 'ok' and state['last_success'] == 123 and state['revision'] == 4
        assert json.loads(conn.execute("SELECT data FROM records WHERE record_id='7'").fetchone()['data'])['contract_id'] == 7


def test_access_error_identifies_stage_and_only_actual_http_codes(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    with db.connection() as conn:
        conn.execute('DELETE FROM sources WHERE character_id=102')
        conn.execute('UPDATE sources SET scopes=? WHERE character_id=101', (dump([STRUCTURES_SCOPE, POS_SCOPE]),))

    # This 401 is a local classification (e.g. ownership), not an HTTP response.
    def local_auth_error(*args):
        raise sso.ExternalError('Владелец источника не подтверждён.', status=401)
    monkeypatch.setattr(sync, 'refresh_source', local_auth_error)
    assert sync.sync_module(db, settings, 1001, 'citadels') == 'error'
    with db.connection() as conn:
        error = conn.execute("SELECT last_error FROM sync_states WHERE corporation_id=1001 AND module='citadels'").fetchone()['last_error']
        assert 'Проверка или обновление авторизации' in error and 'источник #101' in error
        assert 'HTTP' not in error
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=1001 AND module='citadels'")

    monkeypatch.setattr(sync, 'refresh_source', lambda *args: 'private-test-access-token')
    # An actual ESI 403 is surfaced without the upstream body or authorization header.
    monkeypatch.setattr(httpx, 'request', lambda *args, **kwargs: httpx.Response(403, text='do-not-include-upstream-body'))
    assert sync.sync_module(db, settings, 1001, 'citadels') == 'error'
    with db.connection() as conn:
        error = conn.execute("SELECT last_error FROM sync_states WHERE corporation_id=1001 AND module='citadels'").fetchone()['last_error']
        assert 'Получение данных ESI' in error and 'HTTP 403' in error and 'источник #101' in error
        assert 'private-test-access-token' not in error and 'do-not-include-upstream-body' not in error
    assert sync.sync_module(db, settings, 1001, 'pos') == 'error'
    with db.connection() as conn:
        error = conn.execute("SELECT last_error FROM sync_states WHERE corporation_id=1001 AND module='pos'").fetchone()['last_error']
        assert 'Запрос списка POS' in error and 'HTTP 403' in error
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=1001 AND module='pos'")

    def get_pos(settings, path, token, params=None):
        if path.endswith('/starbases'):
            return [{'starbase_id': 17, 'system_id': 42, 'type_id': 1}], {'X-Pages': '1'}
        raise sso.ExternalError('Доступ отклонён.', status=403, http_status=403)
    monkeypatch.setattr(sync, 'esi_get', get_pos)
    monkeypatch.setattr(sync, 'esi_names', lambda *args: {})
    assert sync.sync_module(db, settings, 1001, 'pos') == 'error'
    with db.connection() as conn:
        error = conn.execute("SELECT last_error FROM sync_states WHERE corporation_id=1001 AND module='pos'").fetchone()['last_error']
        assert 'Запрос деталей POS' in error and 'HTTP 403' in error
        assert 'private-test-access-token' not in error


def test_sso_rejection_keeps_http_status_distinct_from_local_status(live_app, monkeypatch):
    _corp_and_sources(live_app)
    monkeypatch.setattr(httpx, 'request', lambda *args, **kwargs: httpx.Response(400, json={'error': 'invalid_grant'}))
    try:
        sso.refresh_source(live_app.state.settings, live_app.state.db, 101, 'esi-corporations.read_corporation_membership.v1')
    except sso.ExternalError as exc:
        assert exc.status == 401  # Application classification triggers fallback.
        assert exc.http_status == 400  # Actual SSO response remains distinguishable.
    else:
        raise AssertionError('A revoked source must not refresh successfully')


def test_partial_cached_failure_delays_and_rotates_to_backup(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    with db.connection() as conn:
        conn.execute('UPDATE sources SET scopes=?', (dump([CONTRACTS_SCOPE]),))
    now = [1_000_000.25]
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: now[0]))
    sync.apply_snapshot(db, settings, 1001, 'contracts', 101, {'7': {'contract_id': 7, 'status': 'in_progress'}})
    with db.connection() as conn:
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=1001 AND module='contracts'")
    monkeypatch.setattr(sync, 'refresh_source', lambda settings, db, char_id, scope: str(char_id))
    calls = []

    def get(settings, path, token, params):
        calls.append((token, params['page']))
        if token == '101' and params['page'] == 1:
            return [{'contract_id': 8}], {'X-Pages': '2', 'cache-control': 'max-age=7200'}
        if token == '101':
            raise sso.ExternalError('Доступ отклонён.', status=403, http_status=403)
        return [{'contract_id': 9}], {'X-Pages': '1'}

    monkeypatch.setattr(sync, 'esi_get', get)
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'error'
    assert calls == [('101', 1), ('101', 2)]  # No immediate repeat via the backup.
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='contracts'").fetchone()
        assert state['last_snapshot_count'] == 1 and state['retry_source_after'] == 101
        assert state['next_allowed_at'] >= math.ceil(now[0]) + 7200
        assert 'HTTP 403' in state['last_error'] and 'Резервный источник' in state['last_error']
        assert conn.execute("SELECT record_id FROM records WHERE module='contracts'").fetchone()['record_id'] == '7'
        deadline = state['next_allowed_at']

    assert sync.sync_module(db, settings, 1001, 'contracts') == 'cached'
    now[0] = deadline - 0.01
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'cached'
    assert calls == [('101', 1), ('101', 2)]
    # The persisted pointer survives initialization/restart.
    db.initialize()
    now[0] = deadline + 0.1
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'ok'
    assert calls == [('101', 1), ('101', 2), ('102', 1)]
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='contracts'").fetchone()
        assert state['retry_source_after'] is None and state['source_character_id'] == 102
        assert state['last_snapshot_count'] == 1
        rows = {r['record_id']: json.loads(r['data']) for r in conn.execute("SELECT record_id,data FROM records WHERE module='contracts'")}
        assert rows['7']['_archived'] and not rows['9']['_archived']


def test_malformed_200_response_keeps_cache_deadline_even_on_first_page(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    with db.connection() as conn:
        conn.execute('UPDATE sources SET scopes=?', (dump([POS_SCOPE]),))
    now = [2_000_000.75]
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(cache, 'time', SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(sync, 'refresh_source', lambda *args: 'secret-access-token')
    calls = []

    def invalid(*args, **kwargs):
        calls.append(1)
        return httpx.Response(200, text='not JSON', headers={'cache-control': 'max-age=7200'})

    monkeypatch.setattr(httpx, 'request', invalid)
    assert sync.sync_module(db, settings, 1001, 'pos') == 'error'
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='pos'").fetchone()
        assert state['next_allowed_at'] >= math.ceil(now[0]) + 7200
        assert 'Запрос списка POS' in state['last_error'] and 'HTTP 200' in state['last_error']
        assert 'secret-access-token' not in state['last_error']
    assert sync.sync_module(db, settings, 1001, 'pos') == 'cached'
    assert calls == [1]


def test_database_save_failure_does_not_refetch_cached_data(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    now = [3_000_000.3]
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: now[0]))
    sync.apply_snapshot(db, settings, 1001, 'members', 101, {'1': {'id': 1, 'name': 'Before'}})
    with db.connection() as conn:
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=1001 AND module='members'")
    calls = []
    monkeypatch.setattr(sync, 'refresh_source', lambda *args: 'token')
    monkeypatch.setattr(sync, 'collect', lambda *args: (calls.append(1) or {'2': {'id': 2}}, True, '', math.ceil(now[0]) + 7200))
    monkeypatch.setattr(sync, 'apply_snapshot', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('secret-database-details')))
    assert sync.sync_module(db, settings, 1001, 'members') == 'error'
    assert sync.sync_module(db, settings, 1001, 'members') == 'cached'
    assert calls == [1]
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='members'").fetchone()
        assert state['next_allowed_at'] >= math.ceil(now[0]) + 7200
        assert 'Сохранение снимка' in state['last_error'] and 'secret-database-details' not in state['last_error']
        assert conn.execute("SELECT record_id FROM records WHERE module='members'").fetchone()['record_id'] == '1'


def test_new_source_only_resets_missing_source_not_cached_error(live_app, monkeypatch):
    _mock_sso(monkeypatch)
    _user(live_app)
    with live_app.state.db.connection() as conn:
        conn.execute("INSERT INTO corporations(id,name,ticker,created_at) VALUES(987600001,'Test Corp','TEST',1)")
        conn.execute("INSERT INTO sync_states(corporation_id,module,status,next_allowed_at) VALUES(987600001,'members','no_source',9999999999)")
        conn.execute("INSERT INTO sync_states(corporation_id,module,status,next_allowed_at,retry_source_after) VALUES(987600001,'contracts','error',9999999999,90000001)")
        conn.execute("INSERT INTO sync_states(corporation_id,module,status,next_allowed_at) VALUES(987600001,'wallets','ok',9999999999)")
    with TestClient(live_app, base_url='https://example.test') as client:
        switch_session(client, live_app, 'boss')
        code = pyotp.TOTP(live_app.state.settings.admin_totp_secret).now()
        assert client.post('/api/auth/mfa', json={'code': code}, headers=csrf(client)).status_code == 200
        assert _callback(client, _start(client, 'source', ['members']), 90000001).headers['location'] == '/?auth=source'
    with live_app.state.db.connection() as conn:
        rows = {row['module']: row for row in conn.execute('SELECT * FROM sync_states WHERE corporation_id=987600001')}
        assert rows['members']['next_allowed_at'] == 0
        assert rows['contracts']['next_allowed_at'] == 9999999999 and rows['contracts']['retry_source_after'] == 90000001
        assert rows['wallets']['next_allowed_at'] == 9999999999


def test_cache_deadline_is_case_insensitive_conservative_and_bounded():
    from email.utils import formatdate

    now = 1_000_000.25
    headers = {'cache-control': 'public, max-age=3600', 'AGE': '3599',
               'Expires': formatdate(now + 7200, usegmt=True)}
    # Age is intentionally not subtracted; use the longest cache hint.
    assert cache.cache_deadline(headers, now) == int(now + 7200)
    assert cache.cache_deadline({'Cache-Control': 'max-age=3600'}, now) == math.ceil(now) + 3600
    assert cache.cache_deadline({'expires': 'not a date'}, now) == 0
    assert cache.cache_deadline({'Cache-Control': 'max-age=' + '9' * 5000}, now) == math.ceil(now) + cache.MAX_CACHE_SECONDS


def test_unexpected_failure_after_a_page_also_preserves_cache_and_snapshot(live_app, monkeypatch):
    _corp_and_sources(live_app)
    db, settings = live_app.state.db, live_app.state.settings
    with db.connection() as conn:
        conn.execute('UPDATE sources SET scopes=?', (dump([CONTRACTS_SCOPE]),))
    now = [4_000_000.5]
    monkeypatch.setattr(sync, 'time', SimpleNamespace(time=lambda: now[0]))
    sync.apply_snapshot(db, settings, 1001, 'contracts', 101, {'7': {'contract_id': 7, 'status': 'outstanding'}})
    with db.connection() as conn:
        conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=1001 AND module='contracts'")
    monkeypatch.setattr(sync, 'refresh_source', lambda settings, db, char_id, scope: str(char_id))
    calls = []

    def get(settings, path, token, params):
        calls.append((token, params['page']))
        if params['page'] == 1:
            return [{'contract_id': 8}], {'X-Pages': '2'}
        raise RuntimeError('secret-from-exception')

    monkeypatch.setattr(sync, 'esi_get', get)
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'error'
    assert sync.sync_module(db, settings, 1001, 'contracts') == 'cached'
    assert calls == [('101', 1), ('101', 2)]  # Generic failures do not switch source.
    with db.connection() as conn:
        state = conn.execute("SELECT * FROM sync_states WHERE corporation_id=1001 AND module='contracts'").fetchone()
        assert state['next_allowed_at'] >= math.ceil(now[0]) + 900
        assert state['last_snapshot_count'] == 1 and state['retry_source_after'] is None
        assert 'secret-from-exception' not in state['last_error']
        assert conn.execute("SELECT record_id FROM records WHERE module='contracts'").fetchone()['record_id'] == '7'


def test_single_page_validation_is_conservative_and_case_insensitive():
    from backend.cache import single_page_response
    assert single_page_response({}, [1])
    assert single_page_response({'x-pages': '1'}, [1])
    assert single_page_response({'X-Pages': '0'}, [])
    assert not single_page_response({'X-Pages': '0'}, {})
    assert not single_page_response({'X-Pages': '2'}, [1])
    assert not single_page_response({'X-Pages': 'invalid'}, [])
    assert not single_page_response({'X-Pages': True}, [])
