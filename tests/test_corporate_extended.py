from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from backend import corporate_sync, sso
from backend.constants import MODULE_SCOPES
from backend.corporate_catalog import EXTENDED_CATEGORIES, EXTENDED_MODULES, EXTENDED_SCOPES
from backend.main import create_app
from backend.pilot_catalog import PILOT_SCOPES
from backend.pilot_sync import decrypt_json
from backend.security import digest
from tests.conftest import csrf, make_settings, switch_session
from tests.test_pilots import pilot_app  # shared fixture

CORP, OTHER, ADMIN, READER = 1001, 1002, 90000001, 90000002


@pytest.fixture
def ext_app(tmp_path):
    settings = replace(make_settings(tmp_path / 'extended.sqlite3'), corporate_extended_enabled=True)
    app = create_app(settings)
    now = int(time.time())
    key = Fernet(settings.token_key.encode())
    scopes = sorted(set(MODULE_SCOPES.values()) | set(EXTENDED_SCOPES))
    with app.state.db.connection() as conn:
        conn.executemany('INSERT INTO users(id,created_at) VALUES(?,?)', [('admin', now), ('reader', now), ('stranger', now)])
        conn.executemany('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)', [(CORP, 'Corp A', 'A', now), (OTHER, 'Corp B', 'B', now)])
        conn.executemany('INSERT INTO characters(id,user_id,name,corporation_id,owner_hash,is_primary,created_at) VALUES(?,?,?,?,?,1,?)', [
            (ADMIN, 'admin', 'Admin', CORP, digest('admin'), now),
            (READER, 'reader', 'Reader', CORP, digest('reader'), now),
            (90000003, 'stranger', 'Stranger', OTHER, digest('stranger'), now),
        ])
        conn.execute('INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,?,?)',
                     (ADMIN, CORP, key.encrypt(b'test-token').decode(), json.dumps(scopes), 'ready', now))
        conn.execute("INSERT INTO roles(id,name,created_at) VALUES('assets-role','Assets role',?)", (now,))
        conn.execute("INSERT INTO role_permissions(role_id,permission) VALUES('assets-role','corp_assets')")
        conn.execute("INSERT INTO role_assignments(user_id,role_id,corporation_id) VALUES('reader','assets-role',?)", (CORP,))
    return app


def _save(app, key, data, *, corp=CORP, complete=True, progress=None):
    module = EXTENDED_MODULES[key]
    corporate_sync._save(app.state.db, app.state.settings, corp, module, ADMIN, data, complete, '', 0, progress, int(time.time()))


def _admin_session(client, app):
    switch_session(client, app, 'admin')
    code = pyotp.TOTP(app.state.settings.admin_totp_secret).now()
    assert client.post('/api/auth/mfa', json={'code': code}, headers=csrf(client)).status_code == 200


def _scope(response):
    return set(parse_qs(urlparse(response.json()['url']).query).get('scope', [''])[0].split())


def _asset(item_id):
    return {'item_id': item_id, 'type_id': 34, 'quantity': 2, 'location_id': 60001,
            'location_type': 'station', 'location_flag': 'Hangar', 'is_singleton': False}


def _job(job_id):
    return {'job_id': job_id, 'installer_id': 1, 'facility_id': 2, 'location_id': 3,
            'activity_id': 1, 'blueprint_id': 4, 'blueprint_type_id': 5,
            'blueprint_location_id': 6, 'output_location_id': 7, 'runs': 1,
            'status': 'delivered', 'duration': 60,
            'start_date': f'2025-01-{job_id:02d}T00:00:00Z', 'end_date': '2025-02-01T00:00:00Z'}


def _project(identifier, date, name):
    return {'id': identifier, 'last_modified': date, 'name': name, 'state': 'Active', 'progress': {}}


def test_opt_in_oauth_disclosure_requests_only_implemented_read_scopes(ext_app, tmp_path):
    with TestClient(ext_app, base_url='https://example.test') as client:
        # With personal collection off, ordinary login is identity-only.
        assert _scope(client.post('/api/auth/start', json={'purpose': 'login'})) == set()
        _admin_session(client, ext_app)
        session = client.get('/api/session').json()
        expected = set(MODULE_SCOPES.values()) | set(EXTENDED_SCOPES)
        assert session['corporate_extended_enabled'] and set(session['corporate_scopes']) == expected
        assert {s for c in session['corporate_disclosure'] for s in c['scopes']} == set(EXTENDED_SCOPES)
        start = client.post('/api/auth/start', json={'purpose': 'source', 'modules': ['members']}, headers=csrf(client))
        assert start.status_code == 200 and _scope(start) == expected
        assert all('.read_' in scope or '.track_members.' in scope for scope in expected)
        assert not any('write' in scope or '.manage_' in scope for scope in expected)
    both = create_app(replace(make_settings(tmp_path / 'both.sqlite3'), corporate_extended_enabled=True, pilot_data_enabled=True))
    with TestClient(both, base_url='https://example.test') as client:
        start = client.post('/api/auth/start', json={'purpose': 'login'})
        assert _scope(start) == set(PILOT_SCOPES) | set(MODULE_SCOPES.values()) | set(EXTENDED_SCOPES)
        basic = client.post('/api/auth/start', json={'purpose': 'login', 'basic': True})
        assert _scope(basic) == set()
    disabled = create_app(make_settings(tmp_path / 'disabled.sqlite3'))
    assert corporate_sync.sync_module(disabled.state.db, disabled.state.settings, CORP, 'assets') == 'disabled'


def test_catalogue_paths_are_get_only_and_fixed(ext_app, monkeypatch):
    seen = []
    monkeypatch.setattr(sso, 'request_json', lambda method, url, **kw: seen.append((method, url)) or ([], {}))
    for module in EXTENDED_MODULES.values():
        path = module.path.format(corp_id=CORP)
        sso.esi_get(ext_app.state.settings, path, 'token')
    assert len(seen) == len(EXTENDED_MODULES)
    assert all(method == 'GET' for method, _ in seen)
    for path in ('/corporations/1001/assets/locations', '/corporations/1001/roles/123',
                 '/corporation/1001/mining/observers/99', '/corporations/1001/../../wallets', '/ui/openwindow/newmail'):
        with pytest.raises(sso.ExternalError):
            sso.esi_get(ext_app.state.settings, path, 'token')


def test_permission_is_per_category_per_corporation_and_history_is_encrypted(ext_app):
    _save(ext_app, 'assets', [{'item_id': 2**53 + 1, 'type_id': 34, 'private': 'corp-value'}])
    _save(ext_app, 'orders', [{'order_id': 1, 'private': 'market-secret'}])
    _save(ext_app, 'assets', [{'item_id': 8, 'private': 'other-corporation'}], corp=OTHER)
    with TestClient(ext_app, base_url='https://example.test') as reader, TestClient(ext_app, base_url='https://example.test') as admin:
        switch_session(reader, ext_app, 'reader')
        _admin_session(admin, ext_app)
        catalog = reader.get(f'/api/corporations/{CORP}/extended')
        assert catalog.status_code == 200 and [x['id'] for x in catalog.json()['categories']] == ['corp_assets']
        item = reader.get(f'/api/corporations/{CORP}/extended/assets').json()['items'][0]
        assert item['item_id'] == str(2**53 + 1) and item['private'] == 'corp-value'
        assert reader.get(f'/api/corporations/{CORP}/extended/orders').status_code == 403
        assert reader.get(f'/api/corporations/{OTHER}/extended/assets').status_code == 403
        assert reader.get(f'/api/corporations/{CORP}/extended/nope').status_code == 404
        assert admin.get(f'/api/corporations/{CORP}/extended/orders').status_code == 200
        with ext_app.state.db.connection() as conn:
            row = conn.execute("SELECT data_encrypted FROM corporate_extended_snapshots WHERE corporation_id=? AND module='assets'", (CORP,)).fetchone()
            assert 'corp-value' not in row[0]
            assert decrypt_json(ext_app.state.settings, row[0])[0]['private'] == 'corp-value'
            assert conn.execute("SELECT 1 FROM audit_log WHERE action='corporate.extended_viewed' AND user_id='reader'").fetchone()
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader'")
        assert reader.get(f'/api/corporations/{CORP}/extended/assets').status_code == 403
        assert reader.get(f'/api/corporations/{CORP}/extended').status_code == 403


def test_revocation_during_decryption_never_returns_data(ext_app, monkeypatch):
    _save(ext_app, 'assets', [{'item_id': 42, 'private': 'hidden-after-revocation'}])
    entered, release = threading.Event(), threading.Event()
    original = corporate_sync.module_data
    def slow(*args):
        result = original(*args)
        entered.set(); assert release.wait(5)
        return result
    monkeypatch.setattr(corporate_sync, 'module_data', slow)
    with TestClient(ext_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, ext_app, 'reader')
        future = pool.submit(reader.get, f'/api/corporations/{CORP}/extended/assets')
        assert entered.wait(5)
        with ext_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader'")
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 403 and 'hidden-after-revocation' not in response.text


def test_complete_paginated_snapshot_and_fail_closed_limits(ext_app, monkeypatch):
    module = EXTENDED_MODULES['assets']
    calls = []
    def get(_s, path, token, params=None):
        calls.append((path, params))
        return [_asset(params['page'])], {'X-Pages': '2', 'Last-Modified': 'x'}
    monkeypatch.setattr(sso, 'esi_get', get)
    data, complete, _, deadline, progress = corporate_sync.collect(ext_app.state.settings, CORP, module, 't')
    assert complete and [x['item_id'] for x in data] == [1, 2] and progress is None
    assert [p['page'] for _, p in calls] == [1, 2]
    # Duplicate IDs can be caused by changing pages; reject the entire snapshot.
    monkeypatch.setattr(sso, 'esi_get', lambda *_args, **_kwargs: ([_asset(1)], {'X-Pages': '2'}))
    with pytest.raises(sso.ExternalError) as exc:
        corporate_sync.collect(ext_app.state.settings, CORP, module, 't')
    assert exc.value.cache_until >= int(time.time()) + 3590
    # Oversize current snapshots are not mislabeled complete and do not overwrite older data.
    monkeypatch.setattr(sso, 'esi_get', lambda *_args, **_kwargs: ([_asset(1)], {'X-Pages': '51'}))
    with pytest.raises(sso.ExternalError, match='50 страниц'):
        corporate_sync.collect(ext_app.state.settings, CORP, module, 't')
    monkeypatch.setattr(sso, 'esi_get', lambda *_args, **_kwargs: ({}, {}))
    with pytest.raises(sso.ExternalError):
        corporate_sync.collect(ext_app.state.settings, CORP, EXTENDED_MODULES['skyhooks'], 't')


def test_history_pages_resume_and_preserve_observed_records(ext_app, monkeypatch):
    module = EXTENDED_MODULES['industry_jobs']
    pages = []
    def get(_s, path, token, params=None):
        assert params['include_completed'] == 'true'
        pages.append(params['page'])
        return [_job(params['page'])], {'X-Pages': '7'}
    monkeypatch.setattr(sso, 'esi_get', get)
    data, complete, warning, cache, progress = corporate_sync.collect(ext_app.state.settings, CORP, module, 'token')
    assert pages == [1, 2, 3, 4, 5] and not complete and progress == {'page': 6}
    corporate_sync._save(ext_app.state.db, ext_app.state.settings, CORP, module, ADMIN, data, complete, warning, cache, progress, int(time.time()))
    pages.clear()
    data, complete, warning, cache, progress = corporate_sync.collect(ext_app.state.settings, CORP, module, 'token', progress)
    assert pages == [1, 6, 7] and complete and progress is None
    corporate_sync._save(ext_app.state.db, ext_app.state.settings, CORP, module, ADMIN, data, complete, warning, cache, progress, int(time.time()))
    data = corporate_sync.module_data(ext_app.state.db, ext_app.state.settings, CORP, module, 0, 20)
    assert data['total'] == 7 and {r['job_id'] for r in data['items']} == set(range(1, 8))
    with ext_app.state.db.connection() as conn:
        assert all('job_id' not in row[0] for row in conn.execute('SELECT data_encrypted FROM corporate_extended_history'))


def test_cursor_overlap_never_replaces_newer_observation(ext_app, monkeypatch):
    module = EXTENDED_MODULES['projects']
    one, two = '11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222'
    seen = []
    def get(_settings, _path, _token, params=None):
        seen.append(params)
        assert params['state'] == 'All' and params['limit'] == 100
        if 'before' not in params:
            return {'projects': [_project(one, '2025-01-02T00:00:00Z', 'new')],
                    'cursor': {'before': 'opaque-older', 'after': 'opaque-newer'}}, {}
        if params['before'] == 'opaque-older':
            return {'projects': [_project(one, '2025-01-01T00:00:00Z', 'old'),
                                 _project(two, '2024-01-01T00:00:00Z', 'older')],
                    'cursor': {'before': 'opaque-end', 'after': 'another'}}, {}
        return {'projects': []}, {}
    monkeypatch.setattr(sso, 'esi_get', get)
    data, complete, warning, cache, progress = corporate_sync.collect(ext_app.state.settings, CORP, module, 't')
    assert complete and progress['before'] == 'opaque-end'
    corporate_sync._save(ext_app.state.db, ext_app.state.settings, CORP, module, ADMIN, data, complete, warning, cache, progress, int(time.time()))
    rows = corporate_sync.module_data(ext_app.state.db, ext_app.state.settings, CORP, module, 0, 10)['items']
    assert {r['id']: r['name'] for r in rows} == {one: 'new', two: 'older'}
    with ext_app.state.db.connection() as conn:
        checkpoint = conn.execute("SELECT progress_encrypted FROM corporate_extended_snapshots WHERE module='projects'").fetchone()[0]
        assert 'opaque' not in checkpoint


def test_source_fallback_403_429_and_previous_cache_protection(ext_app, monkeypatch):
    _save(ext_app, 'assets', [{'item_id': 2, 'private': 'old snapshot'}])
    with ext_app.state.db.connection() as conn:
        conn.execute("UPDATE corporate_extended_snapshots SET next_allowed_at=0 WHERE module='assets'")
    monkeypatch.setattr(sso, 'refresh_source', lambda *_: 'access')
    def deny(*_): raise sso.ExternalError('ESI denied', status=403)
    monkeypatch.setattr(corporate_sync, 'collect', deny)
    assert corporate_sync.sync_module(ext_app.state.db, ext_app.state.settings, CORP, 'assets') == 'forbidden'
    with TestClient(ext_app, base_url='https://example.test') as reader:
        switch_session(reader, ext_app, 'reader')
        assert reader.get(f'/api/corporations/{CORP}/extended/assets').json()['items'] is None
    with ext_app.state.db.connection() as conn:
        row = conn.execute("SELECT * FROM corporate_extended_snapshots WHERE module='assets'").fetchone()
        assert decrypt_json(ext_app.state.settings, row['data_encrypted'])[0]['private'] == 'old snapshot'
        conn.execute("UPDATE corporate_extended_snapshots SET next_allowed_at=0 WHERE module='assets'")
    def rate(*_): raise sso.ExternalError('limited', status=429, retry_after=100)
    monkeypatch.setattr(corporate_sync, 'collect', rate)
    assert corporate_sync.sync_module(ext_app.state.db, ext_app.state.settings, CORP, 'assets') == 'error'
    with ext_app.state.db.connection() as conn:
        row = conn.execute("SELECT * FROM corporate_extended_snapshots WHERE module='assets'").fetchone()
        assert row['status'] == 'forbidden'  # a transient error cannot expose denied data
        assert int(conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()[0]) > time.time()
    assert corporate_sync.sync_module(ext_app.state.db, ext_app.state.settings, CORP, 'orders') == 'rate_limited'


def test_worker_is_bounded_and_advances_new_modules(ext_app, monkeypatch):
    visited = []
    monkeypatch.setattr(sso, 'refresh_source', lambda *_: 't')
    def collect(_settings, _corp, module, _token, _progress):
        visited.append(module.key)
        sample = 1 if module.kind == 'scalar' else {} if module.kind == 'object' else []
        return sample, True, '', 0, None
    monkeypatch.setattr(corporate_sync, 'collect', collect)
    corporate_sync.sync_corporation(ext_app.state.db, ext_app.state.settings, CORP)
    assert len(visited) == corporate_sync.MAX_MODULES_PER_CYCLE
    corporate_sync.sync_corporation(ext_app.state.db, ext_app.state.settings, CORP)
    assert len(visited) == 2 * corporate_sync.MAX_MODULES_PER_CYCLE and len(set(visited)) == len(visited)


def test_missing_required_fields_and_invalid_types_do_not_replace_snapshot(ext_app, monkeypatch):
    _save(ext_app, 'assets', [{**_asset(1), 'private': 'known good'}])
    module = EXTENDED_MODULES['assets']
    incomplete = _asset(2)
    incomplete.pop('location_id')
    monkeypatch.setattr(sso, 'esi_get', lambda *_args, **_kwargs: ([incomplete], {'X-Pages': '1'}))
    with pytest.raises(sso.ExternalError, match='неполную запись'):
        corporate_sync.collect(ext_app.state.settings, CORP, module, 'token')
    invalid = {**_asset(3), 'quantity': True}
    monkeypatch.setattr(sso, 'esi_get', lambda *_args, **_kwargs: ([invalid], {'X-Pages': '1'}))
    with pytest.raises(sso.ExternalError, match='неполную запись'):
        corporate_sync.collect(ext_app.state.settings, CORP, module, 'token')
    stored = corporate_sync.module_data(ext_app.state.db, ext_app.state.settings, CORP, module, 0, 10)
    assert stored['items'][0]['private'] == 'known good'
    for broken in ({'skyhooks': [{}]}, {'skyhooks': [{'id': 1, 'planet_id': 2}, {'id': 1, 'planet_id': 3}]},
                   {'skyhooks': [{'id': True, 'planet_id': 2}]}):
        monkeypatch.setattr(sso, 'esi_get', lambda *_args, value=broken, **_kwargs: (value, {}))
        with pytest.raises(sso.ExternalError):
            corporate_sync.collect(ext_app.state.settings, CORP, EXTENDED_MODULES['skyhooks'], 'token')


def test_corporate_history_save_is_atomic_on_database_failure(ext_app):
    module = EXTENDED_MODULES['industry_jobs']
    _save(ext_app, module.key, [_job(1)])
    with ext_app.state.db.connection() as conn:
        conn.execute("""CREATE TRIGGER reject_history BEFORE INSERT ON corporate_extended_history
                        WHEN NEW.record_id='2' BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
    with pytest.raises(Exception):
        corporate_sync._save(ext_app.state.db, ext_app.state.settings, CORP, module, ADMIN,
                             [_job(1), _job(2)], False, 'partial', 0, {'page': 2}, int(time.time()))
    result = corporate_sync.module_data(ext_app.state.db, ext_app.state.settings, CORP, module, 0, 10)
    assert result['total'] == 1 and result['complete'] and result['items'][0]['job_id'] == 1
    with ext_app.state.db.connection() as conn:
        assert conn.execute("SELECT progress_encrypted FROM corporate_extended_snapshots WHERE module='industry_jobs'").fetchone()[0] is None


def test_alternate_source_is_tried_after_first_denial(ext_app, monkeypatch):
    with ext_app.state.db.connection() as conn:
        conn.execute('INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,?,?)',
                     (READER, CORP, Fernet(ext_app.state.settings.token_key.encode()).encrypt(b'test').decode(),
                      json.dumps(list(EXTENDED_SCOPES)), 'ready', int(time.time()) - 10))
    seen = []
    monkeypatch.setattr(sso, 'refresh_source', lambda _s, _db, source, _scope: str(source))
    def get(_settings, _corp, _module, token, _progress):
        seen.append(int(token))
        if int(token) == ADMIN:
            raise sso.ExternalError('no role', status=403)
        return [_asset(1)], True, '', 0, None
    monkeypatch.setattr(corporate_sync, 'collect', get)
    assert corporate_sync.sync_module(ext_app.state.db, ext_app.state.settings, CORP, 'assets') == 'ok'
    assert seen == [ADMIN, READER]
    with ext_app.state.db.connection() as conn:
        assert conn.execute("SELECT source_character_id FROM corporate_extended_snapshots WHERE module='assets'").fetchone()[0] == READER


def test_disabling_extended_scopes_does_not_silently_restore_broader_source(pilot_app, monkeypatch):
    from backend.security import digest
    from tests.test_pilots import PILOT, CORP as PILOT_CORP
    settings, db = pilot_app.state.settings, pilot_app.state.db
    assert settings.pilot_data_enabled and not settings.corporate_extended_enabled
    previous = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()) | set(EXTENDED_SCOPES))
    current = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    with db.connection() as conn:
        old = Fernet(settings.token_key.encode()).encrypt(b'old-token').decode()
        conn.execute("INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,'ready',?)",
                     (PILOT, PILOT_CORP, old, json.dumps(previous), int(time.time())))
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'signed', 'refresh_token': 'new-token'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'name': 'Owner Pilot',
                        'owner_hash': digest('owner-hash'), 'scopes': current})
    with TestClient(pilot_app, base_url='https://example.test') as client:
        start = client.post('/api/auth/start', json={'purpose': 'login'}).json()
        params = parse_qs(urlparse(start['url']).query)
        callback = client.get('/api/auth/callback', params={'state': params['state'][0], 'code': 'signed'}, follow_redirects=False)
        assert callback.headers['location'] == '/?auth=login'
    with db.connection() as conn:
        source = conn.execute('SELECT * FROM sources WHERE character_id=?', (PILOT,)).fetchone()
        pilot = conn.execute('SELECT * FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
        assert source['state'] == 'reauthorize' and pilot['state'] == 'ready'
        assert source['refresh_token_encrypted'] == pilot['refresh_token_encrypted']
        assert set(json.loads(source['scopes'])) == set(current)


@pytest.mark.parametrize('key,payload', [
    ('member_tracking', [{'character_id': 123}]),
    ('divisions', {}),
    ('member_limit', 100),
    ('projects', {'projects': [], 'cursor': {}}),
    ('freelance_jobs', {'freelance_jobs': [], 'cursor': {}}),
])
def test_non_paginated_corporate_endpoints_refuse_unexpected_pages(ext_app, monkeypatch, key, payload):
    module = EXTENDED_MODULES[key]
    monkeypatch.setattr(sso, 'esi_get', lambda *_args, **_kwargs: (payload, {'x-pages': '2'}))
    with pytest.raises(sso.ExternalError) as exc:
        corporate_sync.collect(ext_app.state.settings, CORP, module, 'token')
    assert exc.value.cache_until >= int(time.time()) + module.ttl - 2


def test_schema_upgrade_is_additive_and_does_not_expand_existing_roles(ext_app):
    # Simulate an existing pilot-1 database: the three new cache tables are
    # absent, but roles, sources, characters and their grants are already live.
    settings, db = ext_app.state.settings, ext_app.state.db
    with db.connection() as conn:
        before_source = tuple(conn.execute('SELECT * FROM sources WHERE character_id=?', (ADMIN,)).fetchone())
        before_char = tuple(conn.execute('SELECT * FROM characters WHERE id=?', (READER,)).fetchone())
        before_roles = [tuple(row) for row in conn.execute('SELECT role_id,permission FROM role_permissions ORDER BY role_id,permission')]
        before_assignments = [tuple(row) for row in conn.execute('SELECT * FROM role_assignments ORDER BY id')]
        conn.execute('DROP TABLE corporate_extended_history')
        conn.execute('DROP TABLE corporate_extended_snapshots')
        conn.execute('DROP TABLE corporate_contract_details')
        conn.execute('DROP TABLE pilot_public_cache')
    upgraded = create_app(settings)
    with upgraded.state.db.connection() as conn:
        assert tuple(conn.execute('SELECT * FROM sources WHERE character_id=?', (ADMIN,)).fetchone()) == before_source
        assert tuple(conn.execute('SELECT * FROM characters WHERE id=?', (READER,)).fetchone()) == before_char
        assert [tuple(row) for row in conn.execute('SELECT role_id,permission FROM role_permissions ORDER BY role_id,permission')] == before_roles
        assert [tuple(row) for row in conn.execute('SELECT * FROM role_assignments ORDER BY id')] == before_assignments
        assert {row['name'] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} >= {
            'corporate_extended_snapshots', 'corporate_extended_history', 'corporate_contract_details', 'pilot_public_cache'}
        director = {row[0] for row in conn.execute("SELECT permission FROM role_permissions WHERE role_id='director'")}
        assert director == {'members', 'contracts', 'structures', 'finance'}
        assert not director.intersection(EXTENDED_CATEGORIES)
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_opt_in_worker_starts_and_visits_corporation_once(ext_app, monkeypatch):
    import types
    import backend.main as main

    # Keep genuine threads and skip only their initial delays. After one cycle
    # they wait for lifespan shutdown instead of racing through more cycles.
    # The name/detail workers also stay asleep; no external request is made.
    class OneCycleStop:
        def __init__(self):
            self.stopped = threading.Event()
        def wait(self, seconds):
            if seconds in (10, 12, 15):
                return self.stopped.is_set()
            return self.stopped.wait()
        def is_set(self):
            return self.stopped.is_set()
        def set(self):
            self.stopped.set()

    visited, done = [], threading.Event()
    monkeypatch.setattr(main, 'threading', types.SimpleNamespace(Event=OneCycleStop, Thread=threading.Thread))
    monkeypatch.setattr(main.sync, 'sync_corporation', lambda *_: None)
    def extended(_db, _settings, corp_id):
        visited.append(corp_id)
        if len(visited) == 2:
            done.set()
    monkeypatch.setattr(main.corporate_sync, 'sync_corporation', extended)
    settings = replace(ext_app.state.settings, start_worker=True)
    app = create_app(settings)
    with TestClient(app, base_url='https://example.test'):
        assert done.wait(5)
    assert visited == [CORP, OTHER]


def test_extension_worker_is_not_started_when_disabled(ext_app, monkeypatch):
    import types
    import backend.main as main

    names = []
    class FakeEvent:
        def set(self): pass
    class FakeThread:
        def __init__(self, *, target, name, daemon):
            names.append(name)
        def start(self): pass
        def join(self, timeout): pass
    monkeypatch.setattr(main, 'threading', types.SimpleNamespace(Event=FakeEvent, Thread=FakeThread))
    settings = replace(ext_app.state.settings, corporate_extended_enabled=False, start_worker=True)
    app = create_app(settings)
    with TestClient(app, base_url='https://example.test'):
        pass
    assert names == ['esi-sync', 'eve-public-names']  # reference names are independent of the corporate extension
