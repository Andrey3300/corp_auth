from __future__ import annotations

import json

from fastapi.testclient import TestClient

from backend import pilot_details, sso
from tests.conftest import csrf, switch_session
from tests.test_pilot_details import permit_next, saved
from tests.test_pilots import PILOT, assign, pilot_app  # shared fixture


def fleet_member(character_id=80):
    return {'character_id': character_id, 'ship_type_id': 1, 'wing_id': -1, 'squad_id': -1,
            'role': 'squad_member', 'role_name': 'Member', 'join_time': '2025-01-01T00:00:00Z',
            'takes_fleet_warp': True, 'solar_system_id': 2, 'private_location': 'system'}


def test_fleet_details_use_known_fleet_and_location_permission_only(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_location')
    fleet = 2**53 + 13
    saved(pilot_app, 'fleet', {'fleet_id': fleet, 'wing_id': 2, 'squad_id': 3, 'role': 'squad_member', 'fleet_boss_id': 4})
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda _s, _d, _id, scope: 'token:' + scope)
    def get(_settings, path, token):
        calls.append((path, token))
        if path.endswith('/members'):
            return [fleet_member()], {}
        if path.endswith('/wings'):
            return [{'id': 42, 'name': 'Wing', 'squads': []}], {}
        return {'motd': '<b>As text</b>', 'is_free_move': True, 'is_registered': False, 'is_voice_enabled': False}, {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(owner, pilot_app, 'owner'); switch_session(reader, pilot_app, 'reader')
        path = f'/api/pilots/{PILOT}/details/'
        assert reader.post(path + 'fleet_info/123', headers=csrf(reader)).status_code == 404
        for kind in ('fleet_info', 'fleet_members', 'fleet_wings'):
            permit_next(pilot_app)
            response = reader.post(path + f'{kind}/{fleet}', headers=csrf(reader))
            assert response.status_code == 200 and response.json()['status'] == 'ok'
        assert [c[0] for c in calls] == [f'/fleets/{fleet}', f'/fleets/{fleet}/members', f'/fleets/{fleet}/wings']
        assert all(token == 'token:esi-fleets.read_fleet.v1' for _, token in calls)
        profile = owner.get(f'/api/pilots/{PILOT}').json()
        fleet_module = next(m for c in profile['categories'] for m in c['modules'] if m['key'] == 'fleet')
        assert {d['key'] for d in fleet_module['details']} == {'fleet_info', 'fleet_members', 'fleet_wings'}
        # Remove the role; an authenticated direct URL cannot bypass it.
        with pilot_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test'")
        assert reader.post(path + f'fleet_members/{fleet}', headers=csrf(reader)).status_code == 404
        with pilot_app.state.db.connection() as conn:
            stored = conn.execute("SELECT data_encrypted FROM pilot_details WHERE character_id=? AND kind='fleet_members'", (PILOT,)).fetchone()[0]
            assert 'private_location' not in stored
            # These are demand-only, never scheduled by the background worker.
            assert all(not d.auto for d in pilot_details.PILOT_DETAILS.values() if d.module == 'fleet')


def test_fleet_rejects_unrelated_paths_and_hides_data_after_403(pilot_app, monkeypatch):
    saved(pilot_app, 'fleet', {'fleet_id': 6, 'wing_id': 2, 'squad_id': 3, 'role': 'squad_member', 'fleet_boss_id': 4})
    calls = []
    monkeypatch.setattr(sso, 'request_json', lambda method, url, **kw: calls.append((method, url)) or ({}, {}))
    settings = pilot_app.state.settings
    for path in ('/fleets/6/members/4', '/fleets/6/../../foo', '/fleets/6/wings/7/squads'):
        try:
            sso.esi_get(settings, path, 'token')
        except sso.ExternalError:
            pass
        else:
            raise AssertionError('unsafe fleet path accepted')
    assert not calls
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ([fleet_member(7)], {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        url = f'/api/pilots/{PILOT}/details/fleet_members/6'
        assert owner.post(url, headers=csrf(owner)).json()['items'] == [fleet_member(7)]
        with pilot_app.state.db.connection() as conn:
            conn.execute("UPDATE pilot_details SET next_allowed_at=0 WHERE character_id=? AND kind='fleet_members'", (PILOT,))
        permit_next(pilot_app)
        def deny(*_):
            raise sso.ExternalError('denied', status=403)
        monkeypatch.setattr(sso, 'esi_get', deny)
        # The click first returns the saved detail and queues a due refresh.
        assert owner.post(url, headers=csrf(owner)).json()['items'] == [fleet_member(7)]
        assert pilot_app.state.detail_refreshes.run_once()
        result = owner.get(url + '/cached').json()
        assert result['items'] is None and result['status'] == 'forbidden'


def test_unexpected_pagination_and_incomplete_fleet_result_keep_old_cache(pilot_app, monkeypatch):
    saved(pilot_app, 'fleet', {'fleet_id': 6, 'wing_id': -1, 'squad_id': -1,
                               'role': 'squad_member', 'fleet_boss_id': 4})
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ([fleet_member(7)], {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        url = f'/api/pilots/{PILOT}/details/fleet_members/6'
        assert owner.post(url, headers=csrf(owner)).json()['status'] == 'ok'
        for result, headers in [([fleet_member(8)], {'X-Pages': '2'}), ([{'character_id': 8}], {})]:
            with pilot_app.state.db.connection() as conn:
                conn.execute("UPDATE pilot_details SET next_allowed_at=0 WHERE character_id=? AND kind='fleet_members'", (PILOT,))
            permit_next(pilot_app)
            monkeypatch.setattr(sso, 'esi_get', lambda *_, r=result, h=headers: (r, h))
            before = owner.post(url, headers=csrf(owner)).json()
            assert before['items'] == [fleet_member(7)]
            assert pilot_app.state.detail_refreshes.run_once()
            response = owner.get(url + '/cached').json()
            assert response['status'] == 'error' and response['items'] == [fleet_member(7)]
