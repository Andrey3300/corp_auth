from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend import public_pilots, sso, sync
from backend.pilot_sync import decrypt_json
from tests.conftest import csrf, switch_session
from tests.test_pilots import CORP, PILOT, pilot_app  # shared fixture


BIO = {'name': 'Owner Pilot', 'birthday': '2005-01-01T00:00:00Z', 'bloodline_id': 1,
       'corporation_id': CORP, 'race_id': 2, 'gender': 'female', 'achievement_score': 10,
       'description': '<script>inert biography</script>'}


def test_public_minimal_mirror_fields_accept_optional_omissions():
    # The pinned mirror requires these biography fields, not description; the
    # history's is_deleted flag is optional too. A zero achievement score is valid.
    minimal = {key: value for key, value in BIO.items() if key != 'description'}
    minimal['achievement_score'] = 0
    assert public_pilots._validate('biography', minimal) == minimal
    history = [{'corporation_id': CORP, 'record_id': 1, 'start_date': '2005-01-01T00:00:00Z'}]
    assert public_pilots._validate('corporation_history', history) == history
    assert public_pilots._validate('corporation_history', []) == []


@pytest.mark.parametrize('field', ['birthday', 'bloodline_id', 'corporation_id', 'gender',
                                   'name', 'race_id', 'achievement_score'])
def test_public_biography_rejects_missing_required_mirror_fields(field):
    missing = dict(BIO)
    del missing[field]
    with pytest.raises(sso.ExternalError, match='неполные публичные сведения'):
        public_pilots._validate('biography', missing)


def test_public_history_rejects_missing_and_duplicate_record_ids():
    row = {'corporation_id': CORP, 'record_id': 1, 'start_date': '2005-01-01T00:00:00Z'}
    for field in ('corporation_id', 'record_id', 'start_date'):
        missing = dict(row)
        del missing[field]
        with pytest.raises(sso.ExternalError):
            public_pilots._validate('corporation_history', [missing])
    with pytest.raises(sso.ExternalError):
        public_pilots._validate('corporation_history', [row, dict(row)])


def permit(app):
    with app.state.db.connection() as conn:
        conn.execute("DELETE FROM app_metadata WHERE key='pilot_public_next'")


def test_public_reads_are_on_demand_cached_encrypted_and_role_checked(pilot_app, monkeypatch):
    calls = []
    def get(_settings, path, token=None, params=None):
        calls.append((path, token))
        if path.endswith('/corporationhistory'):
            return [{'corporation_id': CORP, 'record_id': 2**53 + 3, 'start_date': '2023-01-01T00:00:00Z'}], {}
        return dict(BIO), {}
    monkeypatch.setattr(sso, 'esi_get', get)
    monkeypatch.setattr(sso, 'esi_names', lambda _s, ids: {CORP: 'Corporation Name'})
    with TestClient(pilot_app, base_url='https://example.test') as reader, TestClient(pilot_app, base_url='https://example.test') as stranger:
        switch_session(reader, pilot_app, 'reader'); switch_session(stranger, pilot_app, 'stranger')
        base = f'/api/pilots/{PILOT}/public/'
        assert reader.post(base + 'biography').status_code == 403  # CSRF
        assert stranger.post(base + 'biography', headers=csrf(stranger)).status_code == 404
        bio = reader.post(base + 'biography', headers=csrf(reader)).json()
        assert bio['items']['corporation_name'] == 'Corporation Name' and bio['items']['description'] == BIO['description']
        assert calls == [(f'/characters/{PILOT}', None)]
        # Even another click returns the encrypted local cache without ESI.
        assert reader.post(base + 'biography', headers=csrf(reader)).status_code == 200
        assert len(calls) == 1
        permit(pilot_app)
        history = reader.post(base + 'corporation_history', headers=csrf(reader)).json()
        assert history['items'][0]['record_id'] == str(2**53 + 3)
        assert history['items'][0]['corporation_name'] == 'Corporation Name'
        assert calls[-1] == (f'/characters/{PILOT}/corporationhistory', None)
        assert reader.post(base + 'anything', headers=csrf(reader)).status_code == 404
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404  # not personal consent
    with pilot_app.state.db.connection() as conn:
        row = conn.execute("SELECT * FROM pilot_public_cache WHERE character_id=? AND kind='biography'", (PILOT,)).fetchone()
        assert 'inert biography' not in row['data_encrypted']
        assert decrypt_json(pilot_app.state.settings, row['data_encrypted'])['name'] == 'Owner Pilot'
        assert row['next_allowed_at'] >= row['last_success'] + 86400


def test_bad_response_preserves_old_data_and_403_hides_it(pilot_app, monkeypatch):
    monkeypatch.setattr(sso, 'esi_names', lambda *_: {})
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (dict(BIO), {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        url = f'/api/pilots/{PILOT}/public/biography'
        assert owner.post(url, headers=csrf(owner)).json()['status'] == 'ok'
        with pilot_app.state.db.connection() as conn:
            conn.execute('UPDATE pilot_public_cache SET next_allowed_at=0 WHERE character_id=?', (PILOT,))
        permit(pilot_app)
        monkeypatch.setattr(sso, 'esi_get', lambda *_: ({'name': 'incomplete'}, {}))
        result = owner.post(url, headers=csrf(owner)).json()
        assert result['status'] == 'error' and result['items']['name'] == BIO['name']
        with pilot_app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM pilot_public_cache WHERE character_id=?', (PILOT,)).fetchone()
            assert row['next_allowed_at'] >= int(time.time()) + 86390
            conn.execute('UPDATE pilot_public_cache SET next_allowed_at=0 WHERE character_id=?', (PILOT,))
        permit(pilot_app)
        def deny(*_): raise sso.ExternalError('denied', status=403)
        monkeypatch.setattr(sso, 'esi_get', deny)
        assert owner.post(url, headers=csrf(owner)).status_code == 403
        assert owner.post(url, headers=csrf(owner)).status_code == 429
        with pilot_app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM pilot_public_cache WHERE character_id=?', (PILOT,)).fetchone()
            assert row['status'] == 'forbidden' and decrypt_json(pilot_app.state.settings, row['data_encrypted'])['name'] == BIO['name']


def test_revoked_roster_permission_during_public_request_cannot_disclose(pilot_app, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def get(*_):
        entered.set(); assert release.wait(5)
        return dict(BIO), {}
    monkeypatch.setattr(sso, 'esi_get', get)
    monkeypatch.setattr(sso, 'esi_names', lambda *_: {})
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.post, f'/api/pilots/{PILOT}/public/biography', headers=csrf(reader))
        assert entered.wait(5)
        with pilot_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='member'")
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 404 and 'inert biography' not in response.text


def test_public_cache_unlinked_character_cleanup_and_roster_only_cleanup(pilot_app, monkeypatch):
    other = 80000004
    with pilot_app.state.db.connection() as conn:
        conn.execute("INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(?,?,?,?,?)",
                     (CORP, 'members', str(other), '{"id":80000004,"name":"Unlinked"}', int(time.time())))
    monkeypatch.setattr(sso, 'esi_names', lambda *_: {})
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (dict(BIO), {}))
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        assert reader.post(f'/api/pilots/{other}/public/biography', headers=csrf(reader)).status_code == 200
    sync.apply_snapshot(pilot_app.state.db, pilot_app.state.settings, CORP, 'members', PILOT,
                        {str(PILOT): {'id': PILOT, 'name': 'Owner Pilot'}})
    with pilot_app.state.db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM pilot_public_cache WHERE character_id=?', (other,)).fetchone()
    permit(pilot_app)
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        assert owner.post(f'/api/pilots/{PILOT}/public/biography', headers=csrf(owner)).status_code == 200
        assert owner.delete(f'/api/me/characters/{PILOT}/personal', headers=csrf(owner)).status_code == 200
        with pilot_app.state.db.connection() as conn:
            assert not conn.execute('SELECT 1 FROM pilot_public_cache WHERE character_id=?', (PILOT,)).fetchone()


def test_roster_removed_during_public_error_does_not_recreate_orphan(pilot_app, monkeypatch):
    other = 80000009
    with pilot_app.state.db.connection() as conn:
        conn.execute("INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(?,?,?,?,?)",
                     (CORP, 'members', str(other), '{"id":80000009,"name":"Leaving"}', int(time.time())))
    entered, release = threading.Event(), threading.Event()
    def fail(*_):
        entered.set()
        assert release.wait(5)
        raise sso.ExternalError('temporarily unavailable', status=503)
    monkeypatch.setattr(sso, 'esi_get', fail)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.post, f'/api/pilots/{other}/public/biography', headers=csrf(reader))
        assert entered.wait(5)
        sync.apply_snapshot(pilot_app.state.db, pilot_app.state.settings, CORP, 'members', PILOT,
                            {str(PILOT): {'id': PILOT, 'name': 'Owner Pilot'}})
        release.set()
        assert future.result(timeout=5).status_code == 503
    with pilot_app.state.db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM pilot_public_cache WHERE character_id=?', (other,)).fetchone()


def test_roster_removed_during_public_success_does_not_disclose_or_persist(pilot_app, monkeypatch):
    other = 80000010
    with pilot_app.state.db.connection() as conn:
        conn.execute("INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(?,?,?,?,?)",
                     (CORP, 'members', str(other), '{"id":80000010,"name":"Leaving"}', int(time.time())))
    entered, release = threading.Event(), threading.Event()
    def get(*_):
        entered.set()
        assert release.wait(5)
        return dict(BIO), {}
    monkeypatch.setattr(sso, 'esi_get', get)
    monkeypatch.setattr(sso, 'esi_names', lambda *_: {})
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.post, f'/api/pilots/{other}/public/biography', headers=csrf(reader))
        assert entered.wait(5)
        sync.apply_snapshot(pilot_app.state.db, pilot_app.state.settings, CORP, 'members', PILOT,
                            {str(PILOT): {'id': PILOT, 'name': 'Owner Pilot'}})
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 404 and 'inert biography' not in response.text
    with pilot_app.state.db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM pilot_public_cache WHERE character_id=?', (other,)).fetchone()


def test_public_history_rejects_unexpected_pagination_and_keeps_previous_cache(pilot_app, monkeypatch):
    monkeypatch.setattr(sso, 'esi_names', lambda *_: {})
    history = [{'corporation_id': CORP, 'record_id': 1, 'start_date': '2023-01-01T00:00:00Z'}]
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (history, {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        url = f'/api/pilots/{PILOT}/public/corporation_history'
        assert owner.post(url, headers=csrf(owner)).json()['items'] == history
        with pilot_app.state.db.connection() as conn:
            conn.execute('UPDATE pilot_public_cache SET next_allowed_at=0 WHERE character_id=?', (PILOT,))
        permit(pilot_app)
        newer = [{'corporation_id': CORP, 'record_id': 2, 'start_date': '2024-01-01T00:00:00Z'}]
        monkeypatch.setattr(sso, 'esi_get', lambda *_: (newer, {'X-Pages': '2'}))
        result = owner.post(url, headers=csrf(owner)).json()
        assert result['status'] == 'error' and result['items'] == history
        with pilot_app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM pilot_public_cache WHERE character_id=?', (PILOT,)).fetchone()
            assert row['next_allowed_at'] >= int(time.time()) + 86390
