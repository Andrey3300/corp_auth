"""Recruitment access and automatic collection, using synthetic CCP responses."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import pyotp
from fastapi.testclient import TestClient

from backend import pilot_scheduler, pilot_sync, sso
from backend.constants import MODULE_SCOPES
from backend.main import create_app
from backend.pilot_catalog import CURRENT_SHARING_POLICY, LEGACY_SHARING_POLICY, PILOT_CATEGORIES, PILOT_SCOPES
from backend.security import FLOW_COOKIE, digest
from tests.conftest import csrf, make_settings, switch_session
from tests.test_pilots import ADMIN, CORP, PILOT, assign, pilot_app  # shared fixture

OUTSIDE_CORP = 9191919
SECOND_PILOT = 81000002


def _mfa(client, app):
    response = client.post('/api/auth/mfa', json={'code': pyotp.TOTP(app.state.settings.admin_totp_secret).now()}, headers=csrf(client))
    assert response.status_code == 200


def _mock_ccp(monkeypatch):
    scopes = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    monkeypatch.setattr(sso, 'exchange_code', lambda _s, code, _v: {'access_token': code, 'refresh_token': f'refresh-{code}'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda _s, token: {
        'character_id': int(token), 'name': f'Synthetic Pilot {token}',
        'owner_hash': digest('owner-hash') if int(token) == PILOT else digest(f'owner-{token}'), 'scopes': scopes})
    monkeypatch.setattr(sso, 'character_affiliation', lambda *_: (OUTSIDE_CORP, int(time.time()) + 3600))
    monkeypatch.setattr(pilot_sync, 'corporation_profile', lambda _db, _settings, corp, **_kw: {
        'corporation_id': corp, 'corporation_name': 'Unrelated Corporation', 'ticker': 'EXT'})
    return scopes


def _authorize(client, char_id, purpose='login', *, basic=False):
    headers = csrf(client) if purpose != 'login' else {}
    started = client.post('/api/auth/start', json={'purpose': purpose, 'basic': basic}, headers=headers)
    assert started.status_code == 200
    params = parse_qs(urlparse(started.json()['url']).query)
    result = client.get('/api/auth/callback', params={'state': params['state'][0], 'code': str(char_id)}, follow_redirects=False)
    assert result.headers['location'] == f'/?auth={"login" if purpose == "login" else "linked"}'
    return params


def test_outside_applicant_access_is_limited_to_admin_and_granted_categories(pilot_app):
    db = pilot_app.state.db
    with db.connection() as conn:
        conn.execute("DELETE FROM role_assignments WHERE user_id='reader'")
        conn.execute('UPDATE characters SET corporation_id=?,corporation_name=? WHERE id=?', (OUTSIDE_CORP, 'External', PILOT))
        conn.execute('''UPDATE pilot_authorizations SET sharing_policy=?, consent_corporation_id=NULL,
                        verified_corporation_id=NULL,corporation_checked_at=NULL WHERE character_id=?''', (CURRENT_SHARING_POLICY, PILOT))
    # A corporation-specific assignment does not silently become site-wide.
    assign(pilot_app, corp=CORP, category='pilot_finance')
    with TestClient(pilot_app, base_url='https://example.test') as reader, TestClient(pilot_app, base_url='https://example.test') as admin:
        switch_session(reader, pilot_app, 'reader')
        assert reader.get(f'/api/pilots/{PILOT}').status_code == 404
        assert PILOT not in [item['id'] for item in reader.get('/api/pilots').json()['items']]
        assign(pilot_app, corp=None, category='pilot_finance')
        directory = reader.get('/api/pilots').json()
        assert next(item for item in directory['items'] if item['id'] == PILOT)['visibility'] == 'role'
        profile = reader.get(f'/api/pilots/{PILOT}').json()
        assert {category['id'] for category in profile['categories']} == {'pilot_finance'}
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 1234.5
        assert reader.get(f'/api/pilots/{PILOT}/data/mail').status_code == 404

        switch_session(admin, pilot_app, 'admin')
        assert admin.get(f'/api/pilots/{PILOT}').status_code == 403
        _mfa(admin, pilot_app)
        profile = admin.get(f'/api/pilots/{PILOT}').json()
        assert profile['access_type'] == 'admin'
        assert {category['id'] for category in profile['categories']} == set(PILOT_CATEGORIES)
        assert admin.get(f'/api/pilots/{PILOT}/data/mail').json()['total'] == 1
        assert next(item for item in admin.get('/api/pilots').json()['items'] if item['id'] == PILOT)['visibility'] == 'admin'
        with db.connection() as conn:
            assert conn.execute("SELECT 1 FROM audit_log WHERE user_id='admin' AND action='pilot.data_viewed'").fetchone()
            conn.execute("UPDATE pilot_authorizations SET scopes='[]' WHERE character_id=?", (PILOT,))
        assert admin.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 403
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 403
        with db.connection() as conn:
            conn.execute("UPDATE pilot_authorizations SET state='reauthorize' WHERE character_id=?", (PILOT,))
        assert reader.get(f'/api/pilots/{PILOT}').status_code == 404
        assert admin.get(f'/api/pilots/{PILOT}').json()['authorization_diagnostic'] == 'reauthorize'
        assert admin.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        with db.connection() as conn:
            conn.execute('DELETE FROM pilot_authorizations WHERE character_id=?', (PILOT,))
        assert admin.get(f'/api/pilots/{PILOT}').json()['authorization_diagnostic'] == 'no_consent'
        assert reader.get(f'/api/pilots/{PILOT}').status_code == 404


def test_default_director_requires_explicit_personal_permissions(pilot_app):
    """Reproduce a directory with only the director until a role is changed.

    This is a synthetic scenario, not a diagnosis of any installed database.
    A roster identity alone does not grant private access or directory visibility.
    """
    db = pilot_app.state.db
    with db.connection() as conn:
        conn.execute('UPDATE characters SET corporation_id=?,corporation_name=? WHERE id=?', (OUTSIDE_CORP, 'External', PILOT))
        conn.execute('UPDATE pilot_authorizations SET sharing_policy=? WHERE character_id=?', (CURRENT_SHARING_POLICY, PILOT))
        auth_before = tuple(conn.execute('SELECT refresh_token_encrypted,scopes,state,sharing_policy FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone())
    with TestClient(pilot_app, base_url='https://example.test') as reader, TestClient(pilot_app, base_url='https://example.test') as admin:
        switch_session(reader, pilot_app, 'reader')
        switch_session(admin, pilot_app, 'admin')
        _mfa(admin, pilot_app)
        role = next(role for role in admin.get('/api/admin/roles').json() if role['id'] == 'director')
        assert set(role['permissions']) == {'members', 'contracts', 'structures', 'finance'}
        assigned = admin.post('/api/admin/assignments', json={'user_id': 'reader', 'role_id': 'director', 'corporation_id': None}, headers=csrf(admin))
        assert assigned.status_code == 200
        assert {item['id'] for item in reader.get('/api/pilots').json()['items']} == {80000002}
        assert reader.get(f'/api/pilots/{PILOT}').json()['categories'] == []
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assert next(role for role in admin.get('/api/admin/roles').json() if role['id'] == 'director')['permissions'] == role['permissions']
        # An explicit role edit affects the already assigned user, without
        # modifying the pilot's grant or providing unrelated categories.
        result = admin.put('/api/admin/roles/director', json={'name': 'Director', 'permissions': role['permissions'] + ['pilot_finance']}, headers=csrf(admin))
        assert result.status_code == 200
        assert {80000002, PILOT}.issubset({item['id'] for item in reader.get('/api/pilots').json()['items']})
        assert {category['id'] for category in reader.get(f'/api/pilots/{PILOT}').json()['categories']} == {'pilot_finance'}
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 1234.5
        assert reader.get(f'/api/pilots/{PILOT}/data/mail').status_code == 404
        with db.connection() as conn:
            assert tuple(conn.execute('SELECT refresh_token_encrypted,scopes,state,sharing_policy FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()) == auth_before
        # Permission changes are checked immediately, also for direct URLs.
        assert admin.put('/api/admin/roles/director', json={'name': 'Director', 'permissions': role['permissions']}, headers=csrf(admin)).status_code == 200
        assert PILOT not in {item['id'] for item in reader.get('/api/pilots').json()['items']}
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404


def test_group_consent_survives_affiliation_change_but_corp_role_does_not(pilot_app):
    db = pilot_app.state.db
    with db.connection() as conn:
        conn.execute("DELETE FROM role_assignments WHERE user_id='reader'")
        conn.execute('UPDATE pilot_authorizations SET sharing_policy=? WHERE character_id=?', (CURRENT_SHARING_POLICY, PILOT))
    assign(pilot_app, corp=CORP)
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200
        with db.connection() as conn:
            conn.execute('UPDATE characters SET corporation_id=? WHERE id=?', (OUTSIDE_CORP, PILOT))
            conn.execute('UPDATE pilot_authorizations SET verified_corporation_id=?,corporation_checked_at=? WHERE character_id=?',
                         (OUTSIDE_CORP, int(time.time()), PILOT))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assign(pilot_app, corp=None)
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200
        with db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND corporation_id IS NULL")
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404


def test_migration_and_inflight_old_flow_do_not_broaden_consent(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    scopes = _mock_ccp(monkeypatch)
    _url, state = sso.authorization_url(settings, db, 'login', None, None, scopes, sharing_policy=CURRENT_SHARING_POLICY)
    with db.connection() as conn:
        before = conn.execute("SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module='wallet'", (PILOT,)).fetchone()[0]
        # Reproduce a version-6 database, including a flow already in progress.
        conn.execute('ALTER TABLE oauth_flows DROP COLUMN sharing_policy')
        conn.execute('ALTER TABLE pilot_authorizations DROP COLUMN sharing_policy')
    db.initialize()
    with db.connection() as conn:
        assert conn.execute('SELECT sharing_policy FROM oauth_flows WHERE state_hash=?', (digest(state),)).fetchone()[0] == LEGACY_SHARING_POLICY
        assert conn.execute('SELECT sharing_policy FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0] == LEGACY_SHARING_POLICY
        assert conn.execute("SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module='wallet'", (PILOT,)).fetchone()[0] == before
    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as admin:
        switch_session(admin, pilot_app, 'admin')
        _mfa(admin, pilot_app)
        assert admin.get(f'/api/pilots/{PILOT}').json()['authorization_diagnostic'] == 'legacy_policy'
        assert admin.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        owner.cookies.set(FLOW_COOKIE, state, path='/api/auth/callback')
        assert owner.get('/api/auth/callback', params={'state': state, 'code': str(PILOT)}, follow_redirects=False).headers['location'] == '/?auth=login'
        with db.connection() as conn:
            assert conn.execute('SELECT sharing_policy FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0] == LEGACY_SHARING_POLICY
        assert admin.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        # A new, ordinary login includes the new disclosure and upgrades access,
        # retaining the existing encrypted snapshot rather than demanding a
        # second consent action on the site.
        params = _authorize(owner, PILOT)
        assert set(params['scope'][0].split()) == set(scopes)
        assert admin.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 1234.5
        with db.connection() as conn:
            assert conn.execute('SELECT sharing_policy FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0] == CURRENT_SHARING_POLICY
            assert conn.execute("SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module='wallet'", (PILOT,)).fetchone()[0] == before
        _authorize(owner, PILOT, basic=True)
        with db.connection() as conn:
            assert conn.execute('SELECT sharing_policy FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0] == CURRENT_SHARING_POLICY


def test_successful_login_and_link_wake_worker_and_collect_without_extra_action(tmp_path, monkeypatch):
    scopes = _mock_ccp(monkeypatch)
    monkeypatch.setattr(pilot_scheduler, 'FIRST_PASS_SECONDS', 0.03)
    monkeypatch.setattr(pilot_scheduler, 'BATCH_GAP_SECONDS', 0.01)
    settings = replace(make_settings(tmp_path / 'automatic.sqlite3'), pilot_data_enabled=True, start_worker=True)
    app = create_app(settings)
    db = app.state.db
    now = int(time.time())
    with db.connection() as conn:
        conn.executemany('INSERT INTO users(id,created_at) VALUES(?,?)', [('admin', now), ('director', now), ('ordinary', now)])
        conn.execute('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)', (CORP, 'Home', 'H', now))
        conn.executemany('''INSERT INTO characters(id,user_id,name,corporation_id,owner_hash,is_primary,created_at)
                            VALUES(?,?,?,?,?,1,?)''', [
            (ADMIN, 'admin', 'Admin', CORP, digest('admin'), now),
            (81000010, 'director', 'Director', CORP, digest('director'), now),
            (81000011, 'ordinary', 'Ordinary', CORP, digest('ordinary'), now),
        ])
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'verified-access')
    monkeypatch.setattr(sso, 'esi_get', lambda _s, path, _token, _params=None: ({'subject': 'Synthetic mail', 'body': '<p>Test body</p>'}, {}))
    collected = []
    def collect(_settings, character_id, module, token, _progress):
        assert token == 'verified-access'
        collected.append((character_id, module.key))
        if module.key == 'wallet':
            return 777.25, True, '', 0, None
        if module.key == 'mail':
            return [{'mail_id': 44, 'timestamp': '2025-01-01T00:00:00Z', 'subject': 'Synthetic mail', 'from': 42}], True, '', 0, None
        return [], True, '', 0, None
    monkeypatch.setattr(pilot_sync, 'collect', collect)
    both_mail_bodies = threading.Event()
    original_mail = pilot_sync.sync_one_mail_body
    def mail_body(*args):
        original_mail(*args)
        with db.connection() as conn:
            if conn.execute('SELECT COUNT(*) FROM pilot_mail_bodies WHERE data_encrypted IS NOT NULL').fetchone()[0] >= 2:
                both_mail_bodies.set()
    monkeypatch.setattr(pilot_sync, 'sync_one_mail_body', mail_body)
    initial_scan = threading.Event()
    original_scan = app.state.pilot_jobs._scan
    def scan():
        original_scan()
        initial_scan.set()
    monkeypatch.setattr(app.state.pilot_jobs, '_scan', scan)
    with TestClient(app, base_url='https://example.test') as client:
        assert initial_scan.wait(2)  # The worker is sleeping, not waiting for its next scan.
        params = _authorize(client, PILOT)
        assert set(params['scope'][0].split()) == set(scopes)
        with db.connection() as conn:
            assert conn.execute('SELECT sharing_policy FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0] == CURRENT_SHARING_POLICY
            assert not conn.execute('SELECT 1 FROM characters WHERE id=?', (SECOND_PILOT,)).fetchone()
        _authorize(client, SECOND_PILOT, 'link')
        assert both_mail_bodies.wait(5), 'new grants should wake the worker and continue the first pass promptly'
        assert client.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 777.25
        assert client.post(f'/api/pilots/{SECOND_PILOT}/mail/44', headers=csrf(client)).json()['body'] == 'Test body'
        assert (PILOT, 'mail') in collected and (SECOND_PILOT, 'mail') in collected
        # Superadmin receives all current-policy categories, even though neither
        # applicant belongs to a registered corporation or appears in a roster.
        switch_session(client, app, 'admin')
        assert client.get(f'/api/pilots/{PILOT}').status_code == 403
        _mfa(client, app)
        assert client.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 777.25
        assert client.post(f'/api/pilots/{SECOND_PILOT}/mail/44', headers=csrf(client)).json()['body'] == 'Test body'
        # The actual admin API assigns a group Director with only two categories.
        role = client.put('/api/admin/roles/director', json={'name': 'Director', 'permissions': ['members', 'pilot_finance', 'pilot_mail']}, headers=csrf(client))
        assert role.status_code == 200
        assigned = client.post('/api/admin/assignments', json={'user_id': 'director', 'role_id': 'director', 'corporation_id': None}, headers=csrf(client))
        assert assigned.status_code == 200
        switch_session(client, app, 'director')
        assert {PILOT, SECOND_PILOT}.issubset({item['id'] for item in client.get('/api/pilots').json()['items']})
        assert {c['id'] for c in client.get(f'/api/pilots/{PILOT}').json()['categories']} == {'pilot_finance', 'pilot_mail'}
        assert client.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 777.25
        assert client.get(f'/api/pilots/{PILOT}/data/assets').status_code == 404
        switch_session(client, app, 'ordinary')
        assert client.get(f'/api/pilots/{PILOT}').status_code == 404
        assert PILOT not in {item['id'] for item in client.get('/api/pilots').json()['items']}


def test_current_consent_does_not_require_affiliation_service_at_login(tmp_path, monkeypatch):
    _mock_ccp(monkeypatch)
    monkeypatch.setattr(sso, 'character_affiliation', lambda *_: (_ for _ in ()).throw(sso.ExternalError('temporarily unavailable')))
    settings = replace(make_settings(tmp_path / 'no-affiliation.sqlite3'), pilot_data_enabled=True)
    app = create_app(settings)
    now = int(time.time())
    with app.state.db.connection() as conn:
        conn.execute("INSERT INTO users VALUES('admin',?)", (now,))
        conn.execute('''INSERT INTO characters(id,user_id,name,owner_hash,is_primary,created_at)
                        VALUES(?,'admin','Admin',?,1,?)''', (ADMIN, digest('admin'), now))
    with TestClient(app, base_url='https://example.test') as client:
        _authorize(client, PILOT)
        with app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
            assert row['sharing_policy'] == CURRENT_SHARING_POLICY and row['verified_corporation_id'] is None
        switch_session(client, app, 'admin')
        _mfa(client, app)
        profile = client.get(f'/api/pilots/{PILOT}').json()
        assert profile['access_type'] == 'admin' and len(profile['categories']) == len(PILOT_CATEGORIES)
        assert profile['worker_enabled'] is False


def test_scheduler_prioritizes_new_consent_and_does_not_starve_other_pilots(pilot_app, monkeypatch):
    db = pilot_app.state.db
    with db.connection() as conn:
        source = conn.execute('SELECT * FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
        conn.execute('''INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,
                        consent_corporation_id,verified_corporation_id,corporation_checked_at,updated_at,sharing_policy)
                        VALUES(?,?,?,?,?,?,?,?,?)''', (80000002, source['refresh_token_encrypted'], source['scopes'], 'ready',
                        CORP, CORP, int(time.time()), int(time.time()), CURRENT_SHARING_POLICY))
    monkeypatch.setattr(pilot_scheduler, 'BATCH_GAP_SECONDS', 0.01)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def sync(_db, _settings, char_id):
        calls.append(char_id)
        if len(calls) == 1:
            entered.set()
            assert release.wait(3)
        if len(calls) >= 3:
            finished.set()
    monkeypatch.setattr(pilot_sync, 'sync_pilot', sync)
    scheduler = pilot_scheduler.PilotScheduler(db, pilot_app.state.settings)
    thread = threading.Thread(target=scheduler.run, daemon=True)
    thread.start()
    try:
        assert entered.wait(2)
        scheduler.wake(80000003)  # Newly linked/authorized work jumps ahead of the existing backlog.
        release.set()
        assert finished.wait(3)
        assert calls[:3] == [PILOT, 80000003, 80000002]
    finally:
        release.set()
        scheduler.close()
        thread.join(timeout=2)
    assert not thread.is_alive()


def test_fast_first_pass_respects_pauses_and_removed_grants(pilot_app):
    db = pilot_app.state.db
    with db.connection() as conn:
        conn.execute('DELETE FROM pilot_snapshots WHERE character_id=?', (PILOT,))
    assert pilot_scheduler.first_pass_pending(db, PILOT) is True
    with db.connection() as conn:
        conn.execute("INSERT OR REPLACE INTO app_metadata(key,value) VALUES('esi_cooldown_until',?)", (str(int(time.time()) + 600),))
    assert pilot_scheduler.first_pass_pending(db, PILOT) is False
    with db.connection() as conn:
        conn.execute("DELETE FROM app_metadata WHERE key='esi_cooldown_until'")
        conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)', (f'pilot_error_pause:{PILOT}', str(int(time.time()) + 600)))
    assert pilot_scheduler.first_pass_pending(db, PILOT) is False
    with db.connection() as conn:
        conn.execute("UPDATE pilot_authorizations SET state='reauthorize' WHERE character_id=?", (PILOT,))
    assert pilot_scheduler.first_pass_pending(db, PILOT) is None
    with db.connection() as conn:
        conn.execute('DELETE FROM pilot_authorizations WHERE character_id=?', (PILOT,))
    assert pilot_scheduler.first_pass_pending(db, PILOT) is None


def test_background_mail_backlog_continues_and_respects_throttle(pilot_app, monkeypatch):
    from backend import pilot_details
    from backend.pilot_catalog import PILOT_MODULES

    db, settings = pilot_app.state.db, pilot_app.state.settings
    now = int(time.time())
    with db.connection() as conn:
        conn.execute('UPDATE pilot_authorizations SET scopes=? WHERE character_id=?',
                     (json.dumps([PILOT_MODULES['mail'].scope]), PILOT))
    pilot_sync._save_snapshot(db, settings, PILOT, PILOT_MODULES['mail'], [
        {'mail_id': 56, 'timestamp': '2025-01-02T00:00:00Z', 'subject': 'Synthetic 56', 'from': 42},
        {'mail_id': 57, 'timestamp': '2025-01-03T00:00:00Z', 'subject': 'Synthetic 57', 'from': 42},
    ], True, '', 0, None, now)
    pilot_sync._save_snapshot(db, settings, PILOT, PILOT_MODULES['mail_labels'], {}, True, '', 0, None, now)
    pilot_sync._save_snapshot(db, settings, PILOT, PILOT_MODULES['mail_lists'], [], True, '', 0, None, now)
    assert pilot_scheduler.first_pass_pending(db, PILOT) is False
    with db.connection() as conn:
        conn.execute('INSERT OR REPLACE INTO app_metadata(key,value) VALUES(?,?)', (f'pilot_mail_next:{PILOT}', str(now + 30)))
    assert 28 <= pilot_scheduler.background_delay(db, PILOT) <= 30
    with db.connection() as conn:
        conn.execute('DELETE FROM app_metadata WHERE key=?', (f'pilot_mail_next:{PILOT}',))
    monkeypatch.setattr(pilot_scheduler, 'BACKLOG_SECONDS', 0.02)
    monkeypatch.setattr(pilot_scheduler, 'BATCH_GAP_SECONDS', 0.01)
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ({'subject': 'Synthetic', 'body': 'Text'}, {}))
    monkeypatch.setattr(pilot_details, 'sync_one', lambda *_: None)
    finished = threading.Event()
    original = pilot_sync.sync_one_mail_body
    def simulated_elapsed(*args):
        original(*args)
        with db.connection() as conn:
            # Simulate waiting beyond the real four-second ESI throttle, so
            # this test verifies scheduling without sleeping for each letter.
            conn.execute('DELETE FROM app_metadata WHERE key=?', (f'pilot_mail_next:{PILOT}',))
            count = conn.execute('SELECT COUNT(*) FROM pilot_mail_bodies WHERE character_id=? AND data_encrypted IS NOT NULL', (PILOT,)).fetchone()[0]
            if count == 3:
                finished.set()
    monkeypatch.setattr(pilot_sync, 'sync_one_mail_body', simulated_elapsed)
    scheduler = pilot_scheduler.PilotScheduler(db, settings)
    thread = threading.Thread(target=scheduler.run, daemon=True)
    thread.start()
    try:
        assert finished.wait(3), 'mail queue should continue after the first-pass modules are complete'
    finally:
        scheduler.close()
        thread.join(timeout=2)
    assert not thread.is_alive()


def test_group_role_revocation_and_admin_mfa_are_rechecked_during_read(pilot_app, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from backend import pilots

    with pilot_app.state.db.connection() as conn:
        conn.execute('UPDATE characters SET corporation_id=? WHERE id=?', (OUTSIDE_CORP, PILOT))
        conn.execute('UPDATE pilot_authorizations SET sharing_policy=? WHERE character_id=?', (CURRENT_SHARING_POLICY, PILOT))
    assign(pilot_app, corp=None, category='pilot_finance')
    entered, release = threading.Event(), threading.Event()
    original = pilots.decrypt_json
    def slow_decrypt(*args):
        value = original(*args)
        entered.set()
        assert release.wait(5)
        return value
    monkeypatch.setattr(pilots, 'decrypt_json', slow_decrypt)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        pending = pool.submit(reader.get, f'/api/pilots/{PILOT}/data/wallet')
        assert entered.wait(5)
        with pilot_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND corporation_id IS NULL")
        release.set()
        response = pending.result(timeout=5)
        assert response.status_code == 404 and '1234.5' not in response.text
    entered.clear(); release.clear()
    with TestClient(pilot_app, base_url='https://example.test') as admin, ThreadPoolExecutor() as pool:
        switch_session(admin, pilot_app, 'admin')
        _mfa(admin, pilot_app)
        pending = pool.submit(admin.get, f'/api/pilots/{PILOT}/data/wallet')
        assert entered.wait(5)
        with pilot_app.state.db.connection() as conn:
            conn.execute("UPDATE sessions SET mfa_at=NULL WHERE user_id='admin'")
        release.set()
        response = pending.result(timeout=5)
        assert response.status_code == 403 and '1234.5' not in response.text


def test_feature_disabled_does_not_reveal_candidate_via_personal_role(pilot_app):
    with pilot_app.state.db.connection() as conn:
        conn.execute("DELETE FROM role_assignments WHERE user_id='reader'")
        conn.execute('UPDATE characters SET corporation_id=? WHERE id=?', (OUTSIDE_CORP, PILOT))
        conn.execute('UPDATE pilot_authorizations SET sharing_policy=? WHERE character_id=?', (CURRENT_SHARING_POLICY, PILOT))
    assign(pilot_app, corp=None, category='pilot_finance')
    disabled = create_app(replace(pilot_app.state.settings, pilot_data_enabled=False))
    with TestClient(disabled, base_url='https://example.test') as client:
        switch_session(client, disabled, 'reader')
        assert client.get(f'/api/pilots/{PILOT}').status_code == 404
        assert client.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assert PILOT not in {row['id'] for row in client.get('/api/pilots').json()['items']}


def test_failed_or_identity_only_callback_never_queues_personal_collection(tmp_path, monkeypatch):
    _mock_ccp(monkeypatch)
    settings = replace(make_settings(tmp_path / 'failure.sqlite3'), pilot_data_enabled=True, start_worker=True)
    app = create_app(settings)
    wakes = []
    monkeypatch.setattr(app.state.pilot_jobs, 'wake', lambda char_id: wakes.append(char_id))
    with TestClient(app, base_url='https://example.test') as client:
        _authorize(client, PILOT, basic=True)
        assert not wakes
        with app.state.db.connection() as conn:
            assert not conn.execute('SELECT 1 FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
        monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {
            'character_id': SECOND_PILOT, 'name': 'Synthetic', 'owner_hash': digest('owner'), 'scopes': []})
        started = client.post('/api/auth/start', json={'purpose': 'login'}).json()
        params = parse_qs(urlparse(started['url']).query)
        response = client.get('/api/auth/callback', params={'state': params['state'][0], 'code': str(SECOND_PILOT)}, follow_redirects=False)
        assert response.headers['location'] == '/?auth=failed'
        assert not wakes
        with app.state.db.connection() as conn:
            assert not conn.execute('SELECT 1 FROM pilot_authorizations WHERE character_id=?', (SECOND_PILOT,)).fetchone()


def test_unexpected_worker_failure_is_generic_and_does_not_block_others(pilot_app, monkeypatch):
    with pilot_app.state.db.connection() as conn:
        source = conn.execute('SELECT * FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
        conn.execute('''INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,
                        consent_corporation_id,verified_corporation_id,corporation_checked_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?)''', (80000002, source['refresh_token_encrypted'], source['scopes'], 'ready',
                        CORP, CORP, int(time.time()), int(time.time())))
    monkeypatch.setattr(pilot_scheduler, 'BATCH_GAP_SECONDS', 0.01)
    other_processed = threading.Event()
    secret_error = 'synthetic-private-error-must-not-be-exposed'
    def collect(_db, _settings, char_id):
        if char_id == PILOT:
            raise RuntimeError(secret_error)
        other_processed.set()
    monkeypatch.setattr(pilot_sync, 'sync_pilot', collect)
    app = create_app(replace(pilot_app.state.settings, start_worker=True))
    with TestClient(app, base_url='https://example.test') as client:
        assert other_processed.wait(3)
        switch_session(client, app, 'owner')
        response = client.get(f'/api/pilots/{PILOT}')
        assert response.status_code == 200 and response.json()['worker_error'] is True
        assert secret_error not in response.text
