from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from backend.security import digest
from tests.conftest import switch_session
from tests.test_api import ADMIN_ID, CORP, OTHER_CORP, admin, populated_app  # shared fixtures


MISSING_PILOT = 90000005


def _site_pilot(app):
    now = int(time.time())
    with app.state.db.connection() as conn:
        conn.execute('INSERT INTO users(id,created_at) VALUES(?,?)', ('missing-test', now))
        conn.execute('''INSERT INTO characters(id,user_id,name,corporation_id,corporation_name,owner_hash,is_primary,created_at)
                        VALUES(?,?,?,?,?,?,1,?)''',
                     (MISSING_PILOT, 'missing-test', 'Phantom Test Pilot', CORP, 'Last known Corp', digest('missing-pilot'), now))


def test_search_distinguishes_site_identity_from_snapshot_and_does_not_grant_personal_data(admin, populated_app):
    _site_pilot(populated_app)
    before = admin.get(f'/api/corporations/{CORP}/overview').json()
    assert before['counts']['members'] == 4 and before['linked_members'] == 3
    result = admin.get(f'/api/admin/corporations/{CORP}/roster-search', params={'q': 'pHaNtOm'}).json()
    assert result['snapshot_complete'] and result['snapshot_at']
    assert result['total'] == 1
    assert result['items'][0]['id'] == MISSING_PILOT
    assert result['items'][0]['roster_status'] == 'absent'
    # A site account or site Director role is not evidence of membership. It
    # must not change snapshot totals, or expose any private data by itself.
    assert admin.get(f'/api/corporations/{CORP}/overview').json()['counts']['members'] == 4
    assert MISSING_PILOT not in [item['id'] for item in admin.get(f'/api/corporations/{CORP}/records/members').json()['items']]
    assert admin.get('/api/pilots', params={'q': 'Phantom'}).json()['items'][0]['visibility'] == 'site_admin'
    profile = admin.get(f'/api/pilots/{MISSING_PILOT}').json()
    assert profile['pilot']['site_identity_only'] and profile['categories'] == []
    assert admin.get(f'/api/pilots/{MISSING_PILOT}/data/wallet').status_code == 404


def test_roster_name_fallback_uses_only_matching_site_id_and_preserves_snapshot(admin, populated_app):
    with populated_app.state.db.connection() as conn:
        conn.execute("UPDATE records SET data=? WHERE corporation_id=? AND module='members' AND record_id='90000002'",
                     (json.dumps({'id': 90000002, 'name': ''}), CORP))
        conn.execute("UPDATE records SET data=? WHERE corporation_id=? AND module='members' AND record_id='90000004'",
                     (json.dumps({'id': 90000004, 'name': ''}), CORP))
    response = admin.get(f'/api/corporations/{CORP}/records/members').json()
    items = {item['id']: item for item in response['items']}
    assert items[90000002]['name'] == 'Other Pilot' and items[90000002]['name_source'] == 'site'
    assert items[90000002]['linked_to_site']
    assert items[90000004]['name'] == '' and items[90000004]['name_source'] == 'unresolved'
    assert response['unresolved_names'] == 1
    assert admin.get('/api/pilots/90000002').json()['pilot']['name'] == 'Other Pilot'
    with populated_app.state.db.connection() as conn:
        raw = conn.execute("SELECT data FROM records WHERE corporation_id=? AND module='members' AND record_id='90000002'", (CORP,)).fetchone()[0]
    assert json.loads(raw)['name'] == ''  # no fabricated ESI entry or mutation


def test_diagnostics_require_admin_mfa_and_unconfirmed_snapshots_are_not_called_absent(admin, populated_app):
    _site_pilot(populated_app)
    path = f'/api/admin/corporations/{CORP}/roster-search'
    assert admin.get(path, params={'q': 'Other'}).json()['items'][0]['roster_status'] == 'present'
    assert admin.get(path, params={'q': 'D'}).status_code in (400, 422)
    assert admin.get(path, params={'q': '%_'}).json()['total'] == 0  # literal, not LIKE wildcards
    with populated_app.state.db.connection() as conn:
        conn.execute("UPDATE sync_states SET complete=0 WHERE corporation_id=? AND module='members'", (CORP,))
    result = admin.get(path, params={'q': 'Phantom'}).json()
    assert not result['snapshot_complete'] and result['items'][0]['roster_status'] == 'unknown'
    with TestClient(populated_app, base_url='https://example.test') as reader:
        switch_session(reader, populated_app, 'other-test')
        assert reader.get(path, params={'q': 'Phantom'}).status_code == 403
        assert reader.get('/api/pilots', params={'q': 'Phantom'}).json()['total'] == 0
        assert reader.get(f'/api/pilots/{MISSING_PILOT}').status_code == 404
    with TestClient(populated_app, base_url='https://example.test') as unverified_admin:
        switch_session(unverified_admin, populated_app, 'admin-test')
        assert unverified_admin.get(path, params={'q': 'Phantom'}).status_code == 403
        assert unverified_admin.get('/api/pilots', params={'q': 'Phantom'}).status_code == 403
        assert unverified_admin.get(f'/api/pilots/{MISSING_PILOT}').status_code == 403


def test_search_is_local_unicode_and_paginated(admin, populated_app):
    _site_pilot(populated_app)
    with populated_app.state.db.connection() as conn:
        conn.execute('UPDATE characters SET name=? WHERE id=?', ('Пилот Ёлка', MISSING_PILOT))
    result = admin.get('/api/pilots', params={'q': 'ЁЛК', 'limit': 1, 'offset': 0}).json()
    assert result['total'] == 1 and result['items'][0]['id'] == MISSING_PILOT
    search = admin.get(f'/api/admin/corporations/{OTHER_CORP}/roster-search', params={'q': 'ёлк'}).json()
    assert search['total'] == 1 and search['items'][0]['roster_status'] == 'absent'


def test_roster_exposes_matching_site_alias_without_changing_esi_name_or_membership(admin, populated_app):
    with populated_app.state.db.connection() as conn:
        conn.execute("UPDATE records SET data=? WHERE corporation_id=? AND module='members' AND record_id='90000002'",
                     (json.dumps({'id': 90000002, 'name': 'Older ESI Name'}), CORP))
    response = admin.get(f'/api/corporations/{CORP}/records/members').json()
    item = next(row for row in response['items'] if row['id'] == 90000002)
    assert item['name'] == 'Older ESI Name'
    assert item['site_name'] == 'Other Pilot' and item['name_source'] == 'esi'
    assert item['linked_to_site']
    assert len(response['items']) == 4
    with populated_app.state.db.connection() as conn:
        stored = conn.execute("SELECT data FROM records WHERE corporation_id=? AND module='members' AND record_id='90000002'", (CORP,)).fetchone()[0]
        assert json.loads(stored) == {'id': 90000002, 'name': 'Older ESI Name'}
