from __future__ import annotations

import time
from urllib.parse import urlparse

import pyotp
import pytest
from fastapi.testclient import TestClient

from backend import sync
from backend.constants import APP_BUILD, APP_REVISION, MODULE_SCOPES
from backend.security import digest
from tests.conftest import csrf, switch_session


CORP = 1001
OTHER_CORP = 1002
ADMIN_ID = 90000001
SECONDARY_ID = 90000003


@pytest.fixture
def populated_app(live_app):
    """Explicit test-only records; production startup never inserts these."""
    now = int(time.time())
    with live_app.state.db.connection() as conn:
        conn.executemany('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)', [
            (CORP, 'Test One', 'ONE', now), (OTHER_CORP, 'Test Two', 'TWO', now),
        ])
        conn.executemany('INSERT INTO users(id,created_at) VALUES(?,?)', [('admin-test', now), ('other-test', now)])
        conn.executemany('INSERT INTO characters(id,user_id,name,corporation_id,owner_hash,is_primary,created_at) VALUES(?,?,?,?,?,?,?)', [
            (ADMIN_ID, 'admin-test', 'Admin Pilot', CORP, digest('test-owner-admin'), 1, now),
            (SECONDARY_ID, 'admin-test', 'Linked Pilot', CORP, digest('test-owner-linked'), 0, now),
            (90000002, 'other-test', 'Other Pilot', CORP, digest('test-owner-other'), 1, now),
        ])
        conn.execute('INSERT INTO role_assignments(user_id,role_id,corporation_id) VALUES(?,?,?)', ('other-test', 'member', CORP))
    snapshots = {
        'members': {'90000001': {'id': ADMIN_ID, 'name': 'Admin Pilot'},
                    '90000002': {'id': 90000002, 'name': 'Other Pilot'},
                    '90000003': {'id': SECONDARY_ID, 'name': 'Linked Pilot'},
                    '90000004': {'id': 90000004, 'name': 'Unlinked Pilot'}},
        'contracts': {'7000': {'contract_id': 7000, 'status': 'outstanding'}},
        'citadels': {'8000': {'structure_id': 8000, 'state': 'online'}},
        'pos': {'8100': {'starbase_id': 8100, 'state': 'online'}},
        'wallets': {'1': {'division': 1, 'balance': 1250.0}},
        'journal': {'1:1': {'id': 1, 'division': 1, 'amount': 10}},
        'transactions': {'1:2': {'transaction_id': 2, 'division': 1, 'quantity': 1}},
    }
    for module, items in snapshots.items():
        sync.apply_snapshot(live_app.state.db, live_app.state.settings, CORP, module, ADMIN_ID, items)
    sync.apply_snapshot(live_app.state.db, live_app.state.settings, OTHER_CORP, 'members', ADMIN_ID,
                        {'90100001': {'id': 90100001, 'name': 'Other corporation'}})
    return live_app


@pytest.fixture
def admin(populated_app):
    with TestClient(populated_app, base_url='https://example.test') as client:
        switch_session(client, populated_app, 'admin-test')
        code = pyotp.TOTP(populated_app.state.settings.admin_totp_secret).now()
        assert client.post('/api/auth/mfa', json={'code': code}, headers=csrf(client)).status_code == 200
        yield client


def test_clean_start_has_only_live_authentication_and_no_fictional_data(live_app):
    with TestClient(live_app, base_url='https://example.test') as client:
        health = client.get('/api/health')
        assert health.json() == {'ok': True, 'mode': 'live', 'build': APP_BUILD, 'revision': APP_REVISION}
        assert health.headers['X-Korpus-Build'] == APP_BUILD
        session = client.get('/api/session').json()
        assert session['mode'] == 'live' and session['build'] == APP_BUILD and session['revision'] == APP_REVISION
        assert not session['authenticated'] and not session['characters']
        assert client.get('/api/corporations').status_code == 401
        for path in ('/api/demo/login', '/api/demo/link'):
            assert client.post(path, json={}).status_code in (404, 405)
            assert not client.get('/api/session').json()['authenticated']
        start = client.post('/api/auth/start', json={'purpose': 'login'})
        assert start.status_code == 200
        assert urlparse(start.json()['url']).netloc == 'login.eveonline.com'
    with live_app.state.db.connection() as conn:
        for table in ('users', 'characters', 'corporations', 'sources', 'records'):
            assert conn.execute(f'SELECT COUNT(*) n FROM {table}').fetchone()['n'] == 0


def test_sections_and_roster_are_distinct_from_linked_accounts(admin):
    session = admin.get('/api/session').json()
    assert session['mode'] == 'live' and session['authenticated']
    assert len(session['characters']) == 2
    corps = admin.get('/api/corporations').json()
    assert [c['id'] for c in corps] == [CORP, OTHER_CORP]
    overview = admin.get(f'/api/corporations/{CORP}/overview').json()
    assert overview['counts']['members'] == 4
    assert overview['linked_members'] == 3  # Site-linked characters, not the full corporation.
    assert overview['wallet_total'] == 1250
    for module, count in [('members', 4), ('contracts', 1), ('citadels', 1), ('pos', 1),
                          ('wallets', 1), ('journal', 1), ('transactions', 1)]:
        result = admin.get(f'/api/corporations/{CORP}/records/{module}')
        assert result.status_code == 200 and len(result.json()['items']) == count
        assert result.json()['state']['last_success']
        assert result.json()['state']['last_snapshot_count'] == count
    other = admin.get(f'/api/corporations/{OTHER_CORP}/records/members').json()['items']
    assert len(other) == 1
    assert set(x['id'] for x in other).isdisjoint(x['id'] for x in admin.get(f'/api/corporations/{CORP}/records/members').json()['items'])


def test_csrf_primary_unlink_and_source_removal(admin, populated_app):
    assert admin.post(f'/api/me/characters/{SECONDARY_ID}/primary').status_code == 403
    headers = csrf(admin)
    assert admin.post(f'/api/me/characters/{SECONDARY_ID}/primary', headers=headers).status_code == 200
    chars = admin.get('/api/session').json()['characters']
    assert next(c for c in chars if c['id'] == SECONDARY_ID)['is_primary']
    # Even when not primary, the configured administrator cannot be unlinked.
    assert admin.delete(f'/api/me/characters/{ADMIN_ID}', headers=headers).status_code == 409
    with populated_app.state.db.connection() as conn:
        conn.execute('INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,?,?)',
                     (SECONDARY_ID, CORP, 'test-encrypted-token', '[]', 'ready', int(time.time())))
    assert admin.delete(f'/api/me/characters/{SECONDARY_ID}', headers=headers).status_code == 200
    with populated_app.state.db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM sources WHERE character_id=?', (SECONDARY_ID,)).fetchone()
    assert sum(c['is_primary'] for c in admin.get('/api/session').json()['characters']) == 1


def test_corporation_scope_and_role_changes_are_enforced_on_backend(admin, populated_app):
    admin_headers = csrf(admin)
    role = admin.post('/api/admin/roles', json={'name': 'Финансист', 'permissions': ['finance']}, headers=admin_headers).json()
    assert role['id']
    assert admin.post('/api/admin/assignments', json={'user_id': 'other-test', 'role_id': role['id'], 'corporation_id': OTHER_CORP}, headers=admin_headers).status_code == 200
    with TestClient(populated_app, base_url='https://example.test') as limited:
        switch_session(limited, populated_app, 'other-test')
        corps = {c['id']: c['permissions'] for c in limited.get('/api/corporations').json()}
        assert corps[CORP] == ['members']
        assert corps[OTHER_CORP] == ['finance']
        assert limited.get(f'/api/corporations/{CORP}/records/members').status_code == 200
        assert limited.get(f'/api/corporations/{CORP}/records/wallets').status_code == 403
        assert limited.get(f'/api/corporations/{OTHER_CORP}/records/members').status_code == 403
        assert limited.get(f'/api/corporations/{OTHER_CORP}/records/wallets').status_code == 200
        events = limited.get(f'/api/corporations/{CORP}/events').json()
        assert all(event['module'] == 'members' for event in events)
        assert limited.get('/api/admin/users').status_code == 403
        assert limited.post(f'/api/corporations/{CORP}/sync', headers=csrf(limited)).status_code == 403
        assert admin.post('/api/admin/assignments', json={'user_id': 'other-test', 'role_id': role['id'], 'corporation_id': None}, headers=admin_headers).status_code == 200
        assert limited.get(f'/api/corporations/{CORP}/records/wallets').status_code == 200
        with populated_app.state.db.connection() as conn:
            conn.execute('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)', (1003, 'Later Corporation', 'LATE', int(time.time())))
        assert limited.get('/api/corporations/1003/records/wallets').status_code == 200
        assert admin.put(f"/api/admin/roles/{role['id']}", json={'name': 'Операции', 'permissions': ['contracts']}, headers=admin_headers).status_code == 200
        assert limited.get(f'/api/corporations/{CORP}/records/wallets').status_code == 403
        assert limited.get(f'/api/corporations/{CORP}/records/contracts').status_code == 200
        assert admin.delete(f"/api/admin/roles/{role['id']}", headers=admin_headers).status_code == 200
        assert limited.get(f'/api/corporations/{CORP}/records/contracts').status_code == 403


def test_sync_uses_real_module_dispatch_and_honours_authorization(admin, populated_app, monkeypatch):
    calls = []
    monkeypatch.setattr(sync, 'sync_module', lambda db, settings, corp_id, module: calls.append((corp_id, module)) or 'cached')
    assert admin.post(f'/api/corporations/{CORP}/sync').status_code == 403
    assert calls == []
    assert admin.post(f'/api/corporations/{CORP}/sync', headers=csrf(admin)).status_code == 200
    assert calls == [(CORP, module) for module in MODULE_SCOPES]


def test_live_rejects_framing_even_without_proxy(live_app):
    with TestClient(live_app) as client:
        response = client.get('/api/health')
        assert "frame-ancestors 'none'" in response.headers['content-security-policy']
        assert response.headers['x-frame-options'] == 'DENY'
        assert response.headers['X-Korpus-Build'] == APP_BUILD


def test_unknown_api_never_falls_back_to_index(admin):
    assert admin.get('/api').status_code == 404
    assert admin.get('/api/does-not-exist').status_code == 404
    assert admin.get('/api/corporations/123/records/not_a_module').status_code == 404


def test_contract_archive_does_not_depend_on_second_precision(admin, populated_app, monkeypatch):
    fixed = int(time.time())
    monkeypatch.setattr(sync.time, 'time', lambda: fixed)
    first = {'7001': {'contract_id': 7001, 'status': 'outstanding'},
             '7002': {'contract_id': 7002, 'status': 'in_progress'}}
    sync.apply_snapshot(populated_app.state.db, populated_app.state.settings, CORP, 'contracts', ADMIN_ID, first)
    sync.apply_snapshot(populated_app.state.db, populated_app.state.settings, CORP, 'contracts', ADMIN_ID,
                        {'7002': {'contract_id': 7002, 'status': 'in_progress'}})
    payload = admin.get(f'/api/corporations/{CORP}/records/contracts').json()
    items = {item['contract_id']: item for item in payload['items']}
    assert payload['state']['last_snapshot_count'] == 1
    assert items[7001]['_archived'] is True
    assert items[7002]['_archived'] is False
    sync.apply_snapshot(populated_app.state.db, populated_app.state.settings, CORP, 'contracts', ADMIN_ID,
                        {'7001': {'contract_id': 7001, 'status': 'finished'}})
    items = {item['contract_id']: item for item in admin.get(f'/api/corporations/{CORP}/records/contracts').json()['items']}
    assert items[7001]['_archived'] is False
    assert items[7002]['_archived'] is True
