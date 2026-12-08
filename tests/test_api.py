from __future__ import annotations

import time

from fastapi.testclient import TestClient

from backend import demo
from tests.conftest import csrf, switch_session


def test_demo_four_sections_and_roster_are_distinct_from_linked_accounts(admin):
    session = admin.get('/api/session').json()
    assert session['mode'] == 'demo' and session['authenticated']
    assert len(session['characters']) == 3
    corps = admin.get('/api/corporations').json()
    assert [c['id'] for c in corps] == [demo.CORP_ID, demo.LOGISTICS_ID]
    overview = admin.get(f'/api/corporations/{demo.CORP_ID}/overview').json()
    assert overview['counts']['members'] == 24
    assert overview['linked_members'] == 3  # Site-linked characters, not the full corporation.
    assert overview['wallet_total'] == 49_460_000_000
    for module, count in [('members', 24), ('contracts', 5), ('citadels', 3), ('pos', 2),
                          ('wallets', 7), ('journal', 5), ('transactions', 2)]:
        r = admin.get(f'/api/corporations/{demo.CORP_ID}/records/{module}')
        assert r.status_code == 200 and len(r.json()['items']) == count
        assert r.json()['state']['last_success']
        assert r.json()['state']['last_snapshot_count'] == count
    other = admin.get(f'/api/corporations/{demo.LOGISTICS_ID}/records/members').json()['items']
    assert len(other) == 4
    assert set(x['id'] for x in other).isdisjoint(x['id'] for x in admin.get(f'/api/corporations/{demo.CORP_ID}/records/members').json()['items'])
    assert admin.post('/api/auth/start', json={'purpose': 'login'}).status_code == 503


def test_csrf_link_primary_unlink_and_source_removal(admin, demo_app):
    assert admin.post('/api/demo/link', json={}).status_code == 403
    headers = csrf(admin)
    response = admin.post('/api/demo/link', json={}, headers=headers)
    assert response.status_code == 200
    chars = admin.get('/api/session').json()['characters']
    assert len(chars) == 4
    added = next(c for c in chars if c['name'] == response.json()['name'])
    assert admin.post(f"/api/me/characters/{added['id']}/primary", headers=headers).status_code == 200
    assert next(c for c in admin.get('/api/session').json()['characters'] if c['id'] == added['id'])['is_primary']
    assert admin.post('/api/demo/link', json={'character_id': demo.MEMBERS[2][0]}, headers=headers).status_code == 409
    source_id = demo.MEMBERS[1][0]
    # Give a non-primary attached character a source to check cascade removal.
    with demo_app.state.db.connection() as conn:
        conn.execute("INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,?,?)",
                     (source_id, demo.CORP_ID, 'demo', '[]', 'ready', int(time.time())))
    assert admin.delete(f'/api/me/characters/{source_id}', headers=headers).status_code == 200
    with demo_app.state.db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM sources WHERE character_id=?', (source_id,)).fetchone()
    assert admin.delete(f"/api/me/characters/{added['id']}", headers=headers).status_code == 200
    assert sum(c['is_primary'] for c in admin.get('/api/session').json()['characters']) == 1


def test_corporation_scope_and_role_changes_are_enforced_on_backend(admin, demo_app):
    admin_headers = csrf(admin)
    role = admin.post('/api/admin/roles', json={'name': 'Финансист', 'permissions': ['finance']}, headers=admin_headers).json()
    assert role['id']
    assert admin.post('/api/admin/assignments', json={'user_id': 'demo-other', 'role_id': role['id'], 'corporation_id': demo.LOGISTICS_ID}, headers=admin_headers).status_code == 200
    with TestClient(demo_app) as limited:
        switch_session(limited, demo_app, 'demo-other')
        corps = {c['id']: c['permissions'] for c in limited.get('/api/corporations').json()}
        assert corps[demo.CORP_ID] == ['members']
        assert corps[demo.LOGISTICS_ID] == ['finance']
        assert limited.get(f'/api/corporations/{demo.CORP_ID}/records/members').status_code == 200
        assert limited.get(f'/api/corporations/{demo.CORP_ID}/records/wallets').status_code == 403
        assert limited.get(f'/api/corporations/{demo.LOGISTICS_ID}/records/members').status_code == 403
        assert limited.get(f'/api/corporations/{demo.LOGISTICS_ID}/records/wallets').status_code == 200
        events = limited.get(f'/api/corporations/{demo.CORP_ID}/events').json()
        assert all(event['module'] == 'members' for event in events)
        assert limited.get('/api/admin/users').status_code == 403
        assert limited.post(f'/api/corporations/{demo.CORP_ID}/sync', headers=csrf(limited)).status_code == 403
        assert admin.post('/api/admin/assignments', json={'user_id': 'demo-other', 'role_id': role['id'], 'corporation_id': None}, headers=admin_headers).status_code == 200
        assert limited.get(f'/api/corporations/{demo.CORP_ID}/records/wallets').status_code == 200
        # Group scope covers corporations added after the assignment, without copying grants.
        with demo_app.state.db.connection() as conn:
            conn.execute('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)', (987654323, 'Later Corporation', 'LATE', int(time.time())))
        assert limited.get('/api/corporations/987654323/records/wallets').status_code == 200
        assert admin.put(f"/api/admin/roles/{role['id']}", json={'name': 'Операции', 'permissions': ['contracts']}, headers=admin_headers).status_code == 200
        assert limited.get(f'/api/corporations/{demo.CORP_ID}/records/wallets').status_code == 403
        assert limited.get(f'/api/corporations/{demo.CORP_ID}/records/contracts').status_code == 200
        assert admin.delete(f"/api/admin/roles/{role['id']}", headers=admin_headers).status_code == 200
        assert limited.get(f'/api/corporations/{demo.CORP_ID}/records/contracts').status_code == 403


def test_demo_refresh_does_not_archive_current_contracts(admin):
    headers = csrf(admin)
    assert admin.post(f'/api/corporations/{demo.CORP_ID}/sync', headers=headers).status_code == 200
    contracts = admin.get(f'/api/corporations/{demo.CORP_ID}/records/contracts').json()['items']
    assert all(not c['_archived'] for c in contracts)


def test_live_rejects_framing_even_without_caddy_but_demo_can_be_previewed(demo_app, live_app):
    with TestClient(live_app) as live:
        response = live.get('/api/health')
        assert "frame-ancestors 'none'" in response.headers['content-security-policy']
        assert response.headers['x-frame-options'] == 'DENY'
    with TestClient(demo_app) as demo_client:
        response = demo_client.get('/api/health')
        assert 'frame-ancestors' not in response.headers['content-security-policy']
        assert 'x-frame-options' not in response.headers


def test_unknown_api_never_falls_back_to_index(admin):
    assert admin.get('/api').status_code == 404
    assert admin.get('/api/does-not-exist').status_code == 404
    assert admin.get('/api/corporations/123/records/not_a_module').status_code == 404


def test_contract_archive_does_not_depend_on_second_precision(admin, demo_app, monkeypatch):
    from backend import sync

    # Two successful snapshots within the same second can still have different
    # contents; the older contract must not look active in the newer snapshot.
    fixed = int(time.time())
    monkeypatch.setattr(sync.time, 'time', lambda: fixed)
    first = {'7001': {'contract_id': 7001, 'status': 'outstanding'},
             '7002': {'contract_id': 7002, 'status': 'in_progress'}}
    sync.apply_snapshot(demo_app.state.db, demo_app.state.settings, demo.CORP_ID, 'contracts', 1, first)
    sync.apply_snapshot(demo_app.state.db, demo_app.state.settings, demo.CORP_ID, 'contracts', 1,
                        {'7002': {'contract_id': 7002, 'status': 'in_progress'}})
    payload = admin.get(f'/api/corporations/{demo.CORP_ID}/records/contracts').json()
    items = {item['contract_id']: item for item in payload['items']}
    assert payload['state']['last_snapshot_count'] == 1
    assert items[7001]['_archived'] is True
    assert items[7002]['_archived'] is False
    # If ESI returns it again, it becomes current even within that same second.
    sync.apply_snapshot(demo_app.state.db, demo_app.state.settings, demo.CORP_ID, 'contracts', 1,
                        {'7001': {'contract_id': 7001, 'status': 'finished'}})
    items = {item['contract_id']: item for item in admin.get(f'/api/corporations/{demo.CORP_ID}/records/contracts').json()['items']}
    assert items[7001]['_archived'] is False
    assert items[7002]['_archived'] is True
