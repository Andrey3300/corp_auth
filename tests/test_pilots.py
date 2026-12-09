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

from backend import pilot_sync, sso
from backend.constants import MODULE_SCOPES
from backend.main import create_app
from backend.pilot_catalog import HISTORY_IDENTITIES, PILOT_CATEGORIES, PILOT_MODULES, PILOT_SCOPES
from backend.security import digest
from tests.conftest import csrf, make_settings, switch_session

CORP = 1001
OTHER_CORP = 1002
PILOT = 80000001
ADMIN = 90000001


@pytest.fixture
def pilot_app(tmp_path):
    settings = replace(make_settings(tmp_path / 'pilots.sqlite3'), pilot_data_enabled=True)
    app = create_app(settings)
    now = int(time.time())
    encrypted = Fernet(settings.token_key.encode()).encrypt(b'refresh-secret').decode()
    with app.state.db.connection() as conn:
        conn.executemany('INSERT INTO users(id,created_at) VALUES(?,?)',
                         [('owner', now), ('reader', now), ('stranger', now), ('admin', now)])
        conn.executemany('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)',
                         [(CORP, 'Corp A', 'A', now), (OTHER_CORP, 'Corp B', 'B', now)])
        conn.executemany('''INSERT INTO characters(id,user_id,name,corporation_id,corporation_name,owner_hash,is_primary,created_at)
                            VALUES(?,?,?,?,?,?,1,?)''', [
            (PILOT, 'owner', 'Owner Pilot', CORP, 'Corp A', digest('owner-hash'), now),
            (80000002, 'reader', 'Reader Pilot', CORP, 'Corp A', digest('reader-hash'), now),
            (80000003, 'stranger', 'Stranger Pilot', OTHER_CORP, 'Corp B', digest('stranger-hash'), now),
            (ADMIN, 'admin', 'Admin Pilot', CORP, 'Corp A', digest('admin-hash'), now),
        ])
        conn.execute('INSERT INTO role_assignments(user_id,role_id,corporation_id) VALUES(?,?,?)', ('reader', 'member', CORP))
        conn.execute('INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(?,?,?,?,?)',
                     (CORP, 'members', str(PILOT), json.dumps({'id': PILOT, 'name': 'Owner Pilot'}), now))
        conn.execute('''INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,
                        consent_corporation_id,verified_corporation_id,corporation_checked_at,updated_at) VALUES(?,?,?,?,?,?,?,?)''',
                     (PILOT, encrypted, json.dumps(PILOT_SCOPES), 'ready', CORP, CORP, now, now))
        conn.execute('INSERT INTO app_metadata(key,value) VALUES(?,?)', (f'pilot_corp_retry:{PILOT}', str(now + 3600)))
    pilot_sync._save_snapshot(app.state.db, settings, PILOT, PILOT_MODULES['wallet'], 1234.5, True, '', 0, None, now)
    pilot_sync._save_snapshot(app.state.db, settings, PILOT, PILOT_MODULES['journal'],
                              [{'id': 1, 'date': '2024-01-01T00:00:00Z', 'amount': 100, 'description': 'private memo'}],
                              True, '', 0, None, now)
    pilot_sync._save_snapshot(app.state.db, settings, PILOT, PILOT_MODULES['mail'],
                              [{'mail_id': 55, 'timestamp': '2024-01-01T00:00:00Z', 'subject': 'private subject', 'from': 42}],
                              True, '', 0, None, now)
    return app


def assign(app, user='reader', category='pilot_finance', corp=CORP, role='private-test'):
    with app.state.db.connection() as conn:
        conn.execute('INSERT OR IGNORE INTO roles(id,name,created_at) VALUES(?,?,?)', (role, role, int(time.time())))
        conn.execute('INSERT OR IGNORE INTO role_permissions(role_id,permission) VALUES(?,?)', (role, category))
        conn.execute('INSERT OR IGNORE INTO role_assignments(user_id,role_id,corporation_id) VALUES(?,?,?)', (user, role, corp))


def test_owner_and_separate_category_role_enforced_on_direct_api(pilot_app):
    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(owner, pilot_app, 'owner')
        switch_session(reader, pilot_app, 'reader')
        profile = owner.get(f'/api/pilots/{PILOT}').json()
        assert profile['pilot']['owned'] and profile['authorized']
        assert {c['id'] for c in profile['categories']} == set(PILOT_CATEGORIES)
        assert owner.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 1234.5
        # Roster access alone reveals only identity, not personal categories.
        assert reader.get(f'/api/pilots/{PILOT}').json()['categories'] == []
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assert reader.get(f'/api/pilots/{PILOT}/data/mail').status_code == 404
        assign(pilot_app, corp=OTHER_CORP)
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assign(pilot_app, corp=CORP)
        profile = reader.get(f'/api/pilots/{PILOT}').json()
        assert {c['id'] for c in profile['categories']} == {'pilot_finance'}
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 1234.5
        assert reader.get(f'/api/pilots/{PILOT}/data/mail').status_code == 404
        with pilot_app.state.db.connection() as conn:
            assert conn.execute("SELECT 1 FROM audit_log WHERE action='pilot.data_viewed' AND user_id='reader'").fetchone()
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND corporation_id=? AND role_id='private-test'", (CORP,))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404


def test_stranger_admin_mfa_and_explicit_personal_roles(pilot_app):
    with TestClient(pilot_app, base_url='https://example.test') as stranger, TestClient(pilot_app, base_url='https://example.test') as admin:
        switch_session(stranger, pilot_app, 'stranger')
        assert stranger.get(f'/api/pilots/{PILOT}').status_code == 404
        assert stranger.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        switch_session(admin, pilot_app, 'admin')
        assert admin.get(f'/api/pilots/{PILOT}').status_code == 403
        assert admin.post('/api/auth/mfa', json={'code': pyotp.TOTP(pilot_app.state.settings.admin_totp_secret).now()}, headers=csrf(admin)).status_code == 200
        assert admin.get(f'/api/pilots/{PILOT}').status_code == 200  # corporate roster identity
        assert admin.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        # Direct legacy corporate grants cannot masquerade as personal roles.
        result = admin.put('/api/admin/access', json={'user_id': 'reader', 'corporation_id': CORP, 'permissions': ['pilot_finance']}, headers=csrf(admin))
        assert result.status_code == 400
        assign(pilot_app, user='admin', category='pilot_finance', corp=CORP, role='admin-personal')
        assert admin.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 1234.5


def test_role_consent_scope_and_recent_membership_fail_closed(pilot_app):
    assign(pilot_app)
    with TestClient(pilot_app, base_url='https://example.test') as reader, TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(reader, pilot_app, 'reader')
        switch_session(owner, pilot_app, 'owner')
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200
        now = int(time.time())
        with pilot_app.state.db.connection() as conn:
            conn.execute('UPDATE pilot_authorizations SET corporation_checked_at=? WHERE character_id=?', (now - 7201, PILOT))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assert owner.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200
        with pilot_app.state.db.connection() as conn:
            conn.execute('UPDATE pilot_authorizations SET corporation_checked_at=? WHERE character_id=?', (now, PILOT))
            conn.execute('UPDATE characters SET corporation_id=? WHERE id=?', (OTHER_CORP, PILOT))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        with pilot_app.state.db.connection() as conn:
            conn.execute('UPDATE characters SET corporation_id=? WHERE id=?', (CORP, PILOT))
            conn.execute("UPDATE pilot_authorizations SET state='reauthorize' WHERE character_id=?", (PILOT,))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assert owner.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 403
        with pilot_app.state.db.connection() as conn:
            conn.execute("UPDATE pilot_authorizations SET state='ready',scopes='[]' WHERE character_id=?", (PILOT,))
        assert owner.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 403


def test_full_scope_disclosure_oauth_and_identity_only(tmp_path, monkeypatch):
    settings = replace(make_settings(tmp_path / 'oauth.sqlite3'), pilot_data_enabled=True)
    app = create_app(settings)
    scopes = set(PILOT_SCOPES) | set(MODULE_SCOPES.values())
    monkeypatch.setattr(sso, 'exchange_code', lambda _s, code, verifier: {'access_token': code, 'refresh_token': 'secret-token'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda _s, token: {
        'character_id': int(token), 'name': 'Authenticated', 'owner_hash': digest('test-owner'), 'scopes': sorted(scopes)})
    monkeypatch.setattr(sso, 'character_affiliation', lambda _s, _id: (CORP, int(time.time()) + 3600))
    monkeypatch.setattr(pilot_sync, 'corporation_profile', lambda *_a, **_k: {'corporation_id': CORP, 'corporation_name': 'A', 'ticker': 'A'})
    with TestClient(app, base_url='https://example.test') as client:
        disclosure = client.get('/api/session').json()
        disclosed = {s for c in disclosure['pilot_disclosure'] for s in c['scopes']}
        assert disclosed == set(PILOT_SCOPES)
        assert set(disclosure['corporate_scopes']) == set(MODULE_SCOPES.values())
        start = client.post('/api/auth/start', json={'purpose': 'login'}).json()
        params = parse_qs(urlparse(start['url']).query)
        assert set(params['scope'][0].split()) == scopes
        assert not any('.write_' in s or '.manage_' in s or ':write' in s for s in scopes)
        result = client.get('/api/auth/callback', params={'state': params['state'][0], 'code': str(PILOT)}, follow_redirects=False)
        assert result.headers['location'] == '/?auth=login'
        with app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
            assert row and row['consent_corporation_id'] == CORP
            assert row['refresh_token_encrypted'] != 'secret-token'
            assert Fernet(settings.token_key.encode()).decrypt(row['refresh_token_encrypted'].encode()) == b'secret-token'
            assert not conn.execute('SELECT 1 FROM sources WHERE character_id=?', (PILOT,)).fetchone()
        # Source creation is still reserved for the installation's administrator.
        assert client.post('/api/auth/start', json={'purpose': 'source', 'modules': ['members']}, headers=csrf(client)).status_code == 403
        basic = client.post('/api/auth/start', json={'purpose': 'login', 'basic': True}).json()
        assert 'scope' not in parse_qs(urlparse(basic['url']).query)


def test_callback_rejects_missing_scopes_without_creating_consent(tmp_path, monkeypatch):
    settings = replace(make_settings(tmp_path / 'missing.sqlite3'), pilot_data_enabled=True)
    app = create_app(settings)
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'access', 'refresh_token': 'secret'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'name': 'x', 'owner_hash': digest('x'), 'scopes': []})
    with TestClient(app, base_url='https://example.test') as client:
        params = parse_qs(urlparse(client.post('/api/auth/start', json={'purpose': 'login'}).json()['url']).query)
        result = client.get('/api/auth/callback', params={'state': params['state'][0], 'code': 'any'}, follow_redirects=False)
        assert result.headers['location'] == '/?auth=failed'
        assert not client.get('/api/session').json()['authenticated']
    with app.state.db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM pilot_authorizations').fetchone()
        assert not conn.execute('SELECT 1 FROM users').fetchone()


def test_history_retention_encryption_and_last_character_unlink(pilot_app):
    now = int(time.time())
    settings = pilot_app.state.settings
    pilot_sync._save_snapshot(pilot_app.state.db, settings, PILOT, PILOT_MODULES['journal'],
                              [{'id': 2, 'date': '2024-02-01T00:00:00Z', 'amount': 20}], True, '', 0, None, now)
    with pilot_app.state.db.connection() as conn:
        rows = conn.execute("SELECT * FROM pilot_history WHERE character_id=? AND module='journal'", (PILOT,)).fetchall()
        assert len(rows) == 2  # Older row was not dropped when it aged out of ESI.
        assert all('private memo' not in r['data_encrypted'] for r in rows)
        assert 'private memo' not in conn.execute("SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module='journal'", (PILOT,)).fetchone()[0]
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        history = owner.get(f'/api/pilots/{PILOT}/data/journal').json()
        assert history['total'] == 2 and {r['id'] for r in history['items']} == {1, 2}
        assert owner.delete(f'/api/me/characters/{PILOT}').status_code == 403
        result = owner.delete(f'/api/me/characters/{PILOT}', headers=csrf(owner))
        assert result.status_code == 200 and result.json()['account_deleted']
        assert not owner.get('/api/session').json()['authenticated']
    with pilot_app.state.db.connection() as conn:
        for table in ('pilot_authorizations', 'pilot_snapshots', 'pilot_history', 'pilot_mail_bodies', 'characters'):
            column = 'id' if table == 'characters' else 'character_id'
            assert not conn.execute(f'SELECT 1 FROM {table} WHERE {column}=?', (PILOT,)).fetchone()
        assert not conn.execute("SELECT 1 FROM users WHERE id='owner'").fetchone()


def test_mail_access_csrf_body_cache_and_safe_plain_text(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_mail')
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'checked-token')
    def get(_settings, path, token, params=None):
        calls.append((path, token))
        return {'subject': '<b>test</b>', 'body': '<p>Hello<script>alert(1)</script><br>World &amp; me</p>'}, {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        path = f'/api/pilots/{PILOT}/mail/55'
        assert reader.post(path).status_code == 403
        assert reader.post(f'/api/pilots/{PILOT}/mail/56', headers=csrf(reader)).status_code == 404
        result = reader.post(path, headers=csrf(reader))
        assert result.status_code == 200
        assert '<script>' not in result.json()['body'] and 'World & me' in result.json()['body']
        assert reader.post(path, headers=csrf(reader)).json() == result.json()
        assert len(calls) == 1
        with pilot_app.state.db.connection() as conn:
            encrypted = conn.execute('SELECT data_encrypted FROM pilot_mail_bodies WHERE character_id=? AND mail_id=55', (PILOT,)).fetchone()[0]
            assert 'World' not in encrypted
            assert conn.execute("SELECT 1 FROM audit_log WHERE action='pilot.mail_viewed' AND user_id='reader'").fetchone()
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test'")
        assert reader.post(path, headers=csrf(reader)).status_code == 404


def test_dual_refresh_rotation_is_serialized_and_mirrored(pilot_app, monkeypatch):
    now = int(time.time())
    settings = pilot_app.state.settings
    scopes = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    key = Fernet(settings.token_key.encode())
    with pilot_app.state.db.connection() as conn:
        conn.execute('''INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at)
                        VALUES(?,?,?,?,?,?)''', (PILOT, CORP, key.encrypt(b'r0').decode(), json.dumps(scopes), 'ready', now))
        conn.execute('UPDATE pilot_authorizations SET refresh_token_encrypted=?,scopes=? WHERE character_id=?',
                     (key.encrypt(b'r0').decode(), json.dumps(scopes), PILOT))
    seen = []
    def request(_method, _url, **kwargs):
        original = kwargs['data']['refresh_token']
        seen.append(original)
        time.sleep(.03)
        return {'access_token': 'access', 'refresh_token': f'r{len(seen)}'}, {}
    monkeypatch.setattr(sso, 'request_json', request)
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'owner_hash': digest('owner-hash'), 'scopes': scopes})
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(sso.refresh_source, settings, pilot_app.state.db, PILOT, MODULE_SCOPES['members'])
        b = pool.submit(sso.refresh_pilot, settings, pilot_app.state.db, PILOT, PILOT_MODULES['wallet'].scope)
        assert a.result() == b.result() == 'access'
    assert seen == ['r0', 'r1']
    with pilot_app.state.db.connection() as conn:
        values = [conn.execute(f'SELECT refresh_token_encrypted FROM {table} WHERE character_id=?', (PILOT,)).fetchone()[0]
                  for table in ('sources', 'pilot_authorizations')]
    assert all(key.decrypt(v.encode()) == b'r2' for v in values)


def test_unlink_waits_for_inflight_refresh_and_cannot_resurrect_data(pilot_app, monkeypatch):
    settings = pilot_app.state.settings
    entered, release = threading.Event(), threading.Event()
    scopes = list(PILOT_SCOPES)
    def request(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)
        return {'access_token': 'access', 'refresh_token': 'rotated'}, {}
    monkeypatch.setattr(sso, 'request_json', request)
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'owner_hash': digest('owner-hash'), 'scopes': scopes})
    with TestClient(pilot_app, base_url='https://example.test') as owner, ThreadPoolExecutor(max_workers=2) as pool:
        switch_session(owner, pilot_app, 'owner')
        headers = csrf(owner)
        refresh = pool.submit(sso.refresh_pilot, settings, pilot_app.state.db, PILOT, PILOT_MODULES['wallet'].scope)
        assert entered.wait(5)
        unlink = pool.submit(owner.delete, f'/api/me/characters/{PILOT}', headers=headers)
        time.sleep(.05)
        assert not unlink.done()
        release.set()
        assert refresh.result(timeout=5) == 'access'
        assert unlink.result(timeout=5).status_code == 200
    with pilot_app.state.db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
        assert not conn.execute('SELECT 1 FROM pilot_history WHERE character_id=?', (PILOT,)).fetchone()


def test_mail_body_does_not_cache_an_unexpected_multipage_response(pilot_app, monkeypatch):
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'checked-token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ({'subject': 'partial', 'body': 'incomplete'},
                                                   {'x-pages': '2', 'Cache-Control': 'max-age=3600'}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        response = owner.post(f'/api/pilots/{PILOT}/mail/55', headers=csrf(owner))
        assert response.status_code == 503
        assert 'incomplete' not in response.text
    with pilot_app.state.db.connection() as conn:
        row = conn.execute('SELECT * FROM pilot_mail_bodies WHERE character_id=? AND mail_id=55', (PILOT,)).fetchone()
        assert row['data_encrypted'] is None
        assert row['next_allowed_at'] >= int(time.time()) + 3590


def test_mail_forbidden_stops_background_and_hides_stored_bodies(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_mail')
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'checked-token')
    def forbidden(_settings, path, token, params=None):
        calls.append(path)
        raise sso.ExternalError('ESI отклонил доступ.', status=403, http_status=403)
    monkeypatch.setattr(sso, 'esi_get', forbidden)
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        result = reader.post(f'/api/pilots/{PILOT}/mail/55', headers=csrf(reader))
        assert result.status_code == 403 and len(calls) == 1
        # A category-level denial hides saved mail and suppresses background requests.
        assert reader.get(f'/api/pilots/{PILOT}/data/mail').json()['items'] is None
        for _ in range(3):
            pilot_sync.sync_one_mail_body(pilot_app.state.db, pilot_app.state.settings, PILOT)
        assert len(calls) == 1


def test_disabling_personal_access_deletes_archive_but_not_shared_source(pilot_app):
    settings = pilot_app.state.settings
    encrypted = Fernet(settings.token_key.encode()).encrypt(b'shared').decode()
    with pilot_app.state.db.connection() as conn:
        conn.execute('''INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at)
                        VALUES(?,?,?,?,?,?)''', (PILOT, CORP, encrypted, json.dumps(PILOT_SCOPES), 'ready', int(time.time())))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        result = owner.delete(f'/api/me/characters/{PILOT}/personal', headers=csrf(owner))
        assert result.status_code == 200 and 'CCP' in result.json()['message']
        assert owner.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 403
    with pilot_app.state.db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
        assert not conn.execute('SELECT 1 FROM pilot_history WHERE character_id=?', (PILOT,)).fetchone()
        assert conn.execute("SELECT state FROM sources WHERE character_id=?", (PILOT,)).fetchone()['state'] == 'ready'


def test_int64_identifiers_are_not_rounded_in_browser_json(pilot_app):
    now = int(time.time())
    item = {'item_id': 9007199254740993, 'type_id': 34, 'quantity': 2}
    pilot_sync._save_snapshot(pilot_app.state.db, pilot_app.state.settings, PILOT, PILOT_MODULES['assets'],
                              [item], True, '', 0, None, now)
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        result = owner.get(f'/api/pilots/{PILOT}/data/assets').json()['items'][0]
        assert result['item_id'] == '9007199254740993'
        assert result['type_id'] == 34


def test_background_cycle_is_bounded_and_advances_due_modules(pilot_app, monkeypatch):
    settings = pilot_app.state.settings
    db = pilot_app.state.db
    # Remove all successful states to simulate a newly consented character.
    with db.connection() as conn:
        conn.execute('DELETE FROM pilot_snapshots WHERE character_id=?', (PILOT,))
        conn.execute('DELETE FROM pilot_history WHERE character_id=?', (PILOT,))
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'verified-token')
    monkeypatch.setattr(pilot_sync, 'sync_one_mail_body', lambda *_: None)
    def collect(_settings, _id, module, token, progress):
        calls.append(module.key)
        return (100 if module.kind == 'scalar' else []), True, '', 0, None
    monkeypatch.setattr(pilot_sync, 'collect', collect)
    pilot_sync.sync_pilot(db, settings, PILOT)
    assert calls == ['wallet', 'journal', 'transactions']
    pilot_sync.sync_pilot(db, settings, PILOT)
    assert calls[3:6] == ['assets', 'blueprints', 'mail']
    with db.connection() as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM pilot_snapshots WHERE character_id=?', (PILOT,)).fetchone()['n'] == 6


def test_esi_rate_limit_sets_shared_cooldown_and_owner_sync_is_csrf_protected(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute('DELETE FROM pilot_snapshots WHERE character_id=?', (PILOT,))
    calls = []
    def limited(*_):
        calls.append(1)
        raise sso.ExternalError('ESI ограничил запросы.', status=429, retry_after=1200, http_status=429)
    monkeypatch.setattr(sso, 'refresh_pilot', limited)
    pilot_sync.sync_pilot(db, settings, PILOT)
    pilot_sync.sync_pilot(db, settings, PILOT)
    assert len(calls) == 1
    with db.connection() as conn:
        assert int(conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()[0]) >= int(time.time()) + 1190
    with TestClient(pilot_app, base_url='https://example.test') as reader, TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(reader, pilot_app, 'reader')
        switch_session(owner, pilot_app, 'owner')
        path = f'/api/me/characters/{PILOT}/personal/sync'
        assert owner.post(path).status_code == 403
        assert reader.post(path, headers=csrf(reader)).status_code == 404
        assert owner.post(path, headers=csrf(owner)).status_code == 200
        assert len(calls) == 1  # local request cannot override ESI cooldown


def test_role_can_reach_consented_character_without_roster_sync(pilot_app):
    assign(pilot_app)
    with pilot_app.state.db.connection() as conn:
        conn.execute("DELETE FROM records WHERE module='members' AND record_id=?", (str(PILOT),))
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        assert reader.get(f'/api/pilots/{PILOT}').json()['pilot']['corporation_id'] == CORP
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200


def test_mail_body_archive_does_not_store_plaintext_in_database_file(pilot_app, monkeypatch):
    secret = 'TEST-MAIL-CONTENT-NEVER-PLAINTEXT-527'
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ({'subject': 'body-subject', 'body': f'<a href="showinfo:42">{secret}</a>'}, {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        result = owner.post(f'/api/pilots/{PILOT}/mail/55', headers=csrf(owner)).json()
        assert secret in result['body'] and 'showinfo:42' in result['body_source']
    from pathlib import Path
    base = Path(pilot_app.state.db.path)
    for path in (base, Path(str(base) + '-wal')):
        if path.exists():
            assert secret.encode() not in path.read_bytes()


def test_403_pauses_character_work_before_other_scopes_are_requested(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute('DELETE FROM pilot_snapshots WHERE character_id=?', (PILOT,))
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    calls = []
    def denied(_settings, _id, module, _token, _progress):
        calls.append(module.key)
        raise sso.ExternalError('ESI denied.', status=403, http_status=403)
    monkeypatch.setattr(pilot_sync, 'collect', denied)
    pilot_sync.sync_pilot(db, settings, PILOT)
    pilot_sync.sync_pilot(db, settings, PILOT)
    assert calls == ['wallet']
    with db.connection() as conn:
        assert int(conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_error_pause:{PILOT}',)).fetchone()[0]) > int(time.time())


def test_group_personal_role_does_not_cover_corporations_outside_installation(pilot_app):
    assign(pilot_app, category='pilot_finance', corp=None)
    # A newly registered corporation of this installation is covered.
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200
        with pilot_app.state.db.connection() as conn:
            # This character consented while a member of a corp that is *not*
            # registered in the installation. A global role is not global EVE.
            conn.execute('UPDATE characters SET corporation_id=? WHERE id=?', (99999, PILOT))
            conn.execute('UPDATE pilot_authorizations SET consent_corporation_id=?,verified_corporation_id=? WHERE character_id=?', (99999, 99999, PILOT))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        with pilot_app.state.db.connection() as conn:
            conn.execute("INSERT INTO corporations(id,name,created_at) VALUES(99999,'New group corporation',?)", (int(time.time()),))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200


def test_callback_grant_exchange_fences_inflight_old_refresh(pilot_app, monkeypatch):
    settings, db = pilot_app.state.settings, pilot_app.state.db
    scopes = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    holder_ready, callback_pending, allow_holder = threading.Event(), threading.Event(), threading.Event()
    calls = []
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'signed', 'refresh_token': 'new-grant'})
    def validate(*_):
        callback_pending.set()
        return {'character_id': PILOT, 'name': 'Owner Pilot', 'owner_hash': digest('owner-hash'), 'scopes': scopes}
    monkeypatch.setattr(sso, 'validate_access_token', validate)
    def refresh(_method, _url, **kwargs):
        calls.append(kwargs['data']['refresh_token'])
        return {'access_token': 'signed', 'refresh_token': 'rotated-after-callback'}, {}
    monkeypatch.setattr(sso, 'request_json', refresh)
    def holding_collector():
        with sso.source_lock(PILOT):
            holder_ready.set()
            assert allow_holder.wait(5)
            # The callback has exchanged a new grant while waiting for this
            # character lock: offering the old token could revoke the new one.
            with pytest.raises(sso.ExternalError, match='авторизация|Авторизация'):
                sso.refresh_pilot(settings, db, PILOT, PILOT_MODULES['wallet'].scope)
    with TestClient(pilot_app, base_url='https://example.test') as client, ThreadPoolExecutor(max_workers=2) as pool:
        switch_session(client, pilot_app, 'owner')
        params = parse_qs(urlparse(client.post('/api/auth/start', json={'purpose': 'login'}).json()['url']).query)
        holder = pool.submit(holding_collector)
        assert holder_ready.wait(5)
        callback = pool.submit(client.get, '/api/auth/callback', params={'state': params['state'][0], 'code': 'ok'}, follow_redirects=False)
        assert callback_pending.wait(5)
        allow_holder.set()
        holder.result(timeout=5)
        assert callback.result(timeout=5).headers['location'] == '/?auth=login'
        assert calls == []
        assert sso.refresh_pilot(settings, db, PILOT, PILOT_MODULES['wallet'].scope) == 'signed'
        assert calls == ['new-grant']
    with db.connection() as conn:
        encrypted = conn.execute('SELECT refresh_token_encrypted FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0]
    assert Fernet(settings.token_key.encode()).decrypt(encrypted.encode()) == b'rotated-after-callback'


def test_legacy_encrypted_history_is_migrated_without_losing_or_overwriting_archive(pilot_app):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    legacy = [{'id': 1, 'date': '2024-01-01T00:00:00Z', 'description': 'older version'},
              {'id': 7, 'date': '2024-01-07T00:00:00Z', 'description': 'legacy private'}]
    with db.connection() as conn:
        conn.execute("UPDATE pilot_snapshots SET data_encrypted=? WHERE character_id=? AND module='journal'",
                     (pilot_sync.encrypt_json(settings, legacy), PILOT))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        result = owner.get(f'/api/pilots/{PILOT}/data/journal').json()
        assert result['total'] == 2
        values = {item['id']: item['description'] for item in result['items']}
        assert values == {1: 'private memo', 7: 'legacy private'}
        assert owner.get(f'/api/pilots/{PILOT}/data/journal').json()['total'] == 2
    with db.connection() as conn:
        snapshot = conn.execute("SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module='journal'", (PILOT,)).fetchone()[0]
    assert pilot_sync.decrypt_json(settings, snapshot) == []


def test_failed_legacy_migration_never_replaces_old_snapshot(pilot_app):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    old = pilot_sync.encrypt_json(settings, [{'missing_id': 'private legacy data'}])
    with db.connection() as conn:
        conn.execute("UPDATE pilot_snapshots SET data_encrypted=? WHERE character_id=? AND module='journal'", (old, PILOT))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        assert owner.get(f'/api/pilots/{PILOT}/data/journal').status_code == 503
    with pytest.raises(sso.ExternalError):
        pilot_sync._save_snapshot(db, settings, PILOT, PILOT_MODULES['journal'],
                                  [{'id': 2}], True, '', 0, None, int(time.time()))
    with db.connection() as conn:
        assert conn.execute("SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module='journal'", (PILOT,)).fetchone()[0] == old
        assert conn.execute("SELECT COUNT(*) FROM pilot_history WHERE character_id=? AND module='journal'", (PILOT,)).fetchone()[0] == 1


def test_affiliation_lookup_is_public_read_only_and_checks_identity(pilot_app, monkeypatch):
    seen = []
    def lookup(method, url, **kwargs):
        seen.append((method, url, kwargs))
        return [{'character_id': PILOT, 'corporation_id': CORP}], {'Cache-Control': 'max-age=4000'}
    monkeypatch.setattr(sso, 'request_json', lookup)
    before = int(time.time())
    corp, deadline = sso.character_affiliation(pilot_app.state.settings, PILOT)
    assert corp == CORP and deadline >= before + 4000
    method, url, args = seen[0]
    assert method == 'POST' and url == sso.ESI_BASE + '/characters/affiliation'
    assert args['json_body'] == [PILOT] and 'Authorization' not in args['headers']
    monkeypatch.setattr(sso, 'request_json', lambda *_a, **_k: ([{'character_id': PILOT + 1, 'corporation_id': CORP}], {}))
    with pytest.raises(sso.ExternalError):
        sso.character_affiliation(pilot_app.state.settings, PILOT)


def test_affiliation_cache_is_not_refreshed_early_or_falsely_redated(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        checked = conn.execute('SELECT corporation_checked_at FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0]
    monkeypatch.setattr(sso, 'character_affiliation', lambda *_: pytest.fail('must not request inside ESI cache'))
    assert pilot_sync.verified_corporation(db, settings, PILOT) == (CORP, checked)
    pilot_sync._refresh_corporation(db, settings, PILOT)
    with db.connection() as conn:
        assert conn.execute('SELECT corporation_checked_at FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0] == checked
        # A very long upstream cache must not extend local trust indefinitely.
        conn.execute('UPDATE pilot_authorizations SET corporation_checked_at=? WHERE character_id=?', (int(time.time()) - 7201, PILOT))
    assign(pilot_app)
    with pytest.raises(sso.ExternalError):
        pilot_sync.verified_corporation(db, settings, PILOT)
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404


def test_affiliation_change_stops_role_access_until_new_consent(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    assign(pilot_app)
    now = int(time.time())
    with db.connection() as conn:
        conn.execute('UPDATE app_metadata SET value=? WHERE key=?', (str(now - 1), f'pilot_corp_retry:{PILOT}'))
    calls = []
    def lookup(*_):
        calls.append(1)
        return OTHER_CORP, now + 3600
    monkeypatch.setattr(sso, 'character_affiliation', lookup)
    pilot_sync._refresh_corporation(db, settings, PILOT)
    pilot_sync._refresh_corporation(db, settings, PILOT)
    assert len(calls) == 1
    with TestClient(pilot_app, base_url='https://example.test') as reader, TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(reader, pilot_app, 'reader')
        switch_session(owner, pilot_app, 'owner')
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assert owner.get(f'/api/pilots/{PILOT}').json()['sharing_state'] == 'changed'
        assert owner.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200


def test_old_membership_migration_invalidates_prior_unverified_timestamp(tmp_path):
    settings = replace(make_settings(tmp_path / 'migration.sqlite3'), pilot_data_enabled=True)
    app = create_app(settings)
    now = int(time.time())
    with app.state.db.connection() as conn:
        conn.execute("INSERT INTO users VALUES('owner',?)", (now,))
        conn.execute("INSERT INTO characters(id,user_id,name,created_at) VALUES(?,'owner','pilot',?)", (PILOT, now))
        conn.execute('''INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,consent_corporation_id,verified_corporation_id,corporation_checked_at,updated_at)
                        VALUES(?,?,?,'ready',?,?,?,?)''', (PILOT, 'encrypted', '[]', CORP, CORP, now, now))
        # Simulate the early experimental table layout before this column.
        conn.execute('ALTER TABLE pilot_authorizations DROP COLUMN verified_corporation_id')
    app.state.db.initialize()
    with app.state.db.connection() as conn:
        row = conn.execute('SELECT * FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
        assert row['consent_corporation_id'] == CORP
        assert row['verified_corporation_id'] is None and row['corporation_checked_at'] is None


def test_near_exhausted_global_esi_error_budget_pauses_other_requests(pilot_app, monkeypatch):
    import httpx
    calls = []
    monkeypatch.setattr(sso, '_ESI_HOLD_UNTIL', 0.0)
    def request(*args, **kwargs):
        calls.append((args, kwargs))
        return httpx.Response(403, json={'error': 'forbidden'},
                              headers={'X-Esi-Error-Limit-Remain': '3', 'X-Esi-Error-Limit-Reset': '25'})
    monkeypatch.setattr(httpx, 'request', request)
    with pytest.raises(sso.ExternalError) as first:
        sso.esi_get(pilot_app.state.settings, f'/characters/{PILOT}/wallet', 'token')
    assert first.value.status == 403
    with pytest.raises(sso.ExternalError) as paused:
        sso.esi_get(pilot_app.state.settings, f'/characters/{PILOT}/assets', 'token')
    assert paused.value.status == 429 and 1 <= paused.value.retry_after <= 25
    assert len(calls) == 1
    monkeypatch.setattr(sso, '_ESI_HOLD_UNTIL', 0.0)


def test_repeated_403s_do_not_starve_unseen_pilot_sections(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute('DELETE FROM pilot_snapshots WHERE character_id=?', (PILOT,))
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    calls = []
    def denied(_settings, _id, module, _token, _progress):
        calls.append(module.key)
        raise sso.ExternalError('ESI denied.', status=403, http_status=403)
    monkeypatch.setattr(pilot_sync, 'collect', denied)
    for _ in range(4):
        pilot_sync.sync_pilot(db, settings, PILOT)
        # Simulate expiration of the per-character and per-module pauses.
        with db.connection() as conn:
            conn.execute('UPDATE app_metadata SET value=? WHERE key=?', ('0', f'pilot_error_pause:{PILOT}'))
            conn.execute('UPDATE pilot_snapshots SET next_allowed_at=0 WHERE character_id=?', (PILOT,))
    assert calls == ['wallet', 'journal', 'transactions', 'assets']


def test_failed_scoped_callback_marks_prior_grants_for_reauthorization(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    assign(pilot_app)
    old = Fernet(settings.token_key.encode()).encrypt(b'old-token').decode()
    with db.connection() as conn:
        conn.execute("INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,'ready',?)",
                     (PILOT, CORP, old, json.dumps(list(MODULE_SCOPES.values())), int(time.time())))
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'signed', 'refresh_token': 'new-token'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'name': 'Owner Pilot',
                        'owner_hash': digest('owner-hash'), 'scopes': []})
    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(owner, pilot_app, 'owner'); switch_session(reader, pilot_app, 'reader')
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200
        start = owner.post('/api/auth/start', json={'purpose': 'login'}).json()
        params = parse_qs(urlparse(start['url']).query)
        callback = owner.get('/api/auth/callback', params={'state': params['state'][0], 'code': 'signed'}, follow_redirects=False)
        assert callback.headers['location'] == '/?auth=failed'
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404
        assert owner.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 403
    with db.connection() as conn:
        assert conn.execute('SELECT state FROM sources WHERE character_id=?', (PILOT,)).fetchone()[0] == 'reauthorize'
        assert conn.execute('SELECT state FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0] == 'reauthorize'
        assert conn.execute('SELECT COUNT(*) FROM pilot_history WHERE character_id=?', (PILOT,)).fetchone()[0] > 0


def test_affiliation_observation_persists_even_if_later_callback_is_rejected(pilot_app, monkeypatch):
    db = pilot_app.state.db
    assign(pilot_app)
    now = int(time.time())
    with db.connection() as conn:
        conn.execute('UPDATE app_metadata SET value=? WHERE key=?', ('0', f'pilot_corp_retry:{PILOT}'))
    scopes = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'signed', 'refresh_token': 'new-token'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'name': 'Owner Pilot',
                        'owner_hash': digest('owner-hash'), 'scopes': scopes})
    monkeypatch.setattr(sso, 'character_affiliation', lambda *_: (OTHER_CORP, now + 3600))
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        start = reader.post('/api/auth/start', json={'purpose': 'link'}, headers=csrf(reader)).json()
        params = parse_qs(urlparse(start['url']).query)
        callback = reader.get('/api/auth/callback', params={'state': params['state'][0], 'code': 'signed'}, follow_redirects=False)
        assert callback.headers['location'] == '/?auth=failed'  # belongs to another account
        with db.connection() as conn:
            row = conn.execute('SELECT * FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
            assert row['verified_corporation_id'] == OTHER_CORP and row['corporation_checked_at'] >= now
            assert row['state'] == 'reauthorize'
            assert int(conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_corp_retry:{PILOT}',)).fetchone()[0]) >= now + 3600
            # Even if another operator subsequently re-enables a stale grant,
            # the separately committed verification still denies the old corp.
            conn.execute("UPDATE pilot_authorizations SET state='ready' WHERE character_id=?", (PILOT,))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 404


def test_successful_broad_login_restores_ready_corporate_source_with_new_grant(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        old = Fernet(settings.token_key.encode()).encrypt(b'old-token').decode()
        conn.execute("INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,'ready',?)",
                     (PILOT, CORP, old, json.dumps(list(MODULE_SCOPES.values())), int(time.time())))
    scopes = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'signed', 'refresh_token': 'new-token'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'name': 'Owner Pilot',
                        'owner_hash': digest('owner-hash'), 'scopes': scopes})
    with TestClient(pilot_app, base_url='https://example.test') as client:
        start = client.post('/api/auth/start', json={'purpose': 'login'}).json()
        params = parse_qs(urlparse(start['url']).query)
        assert client.get('/api/auth/callback', params={'state': params['state'][0], 'code': 'signed'}, follow_redirects=False).headers['location'] == '/?auth=login'
    with db.connection() as conn:
        a = conn.execute('SELECT state,refresh_token_encrypted FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
        b = conn.execute('SELECT state,refresh_token_encrypted FROM sources WHERE character_id=?', (PILOT,)).fetchone()
        assert a['state'] == b['state'] == 'ready' and a['refresh_token_encrypted'] == b['refresh_token_encrypted']
        assert Fernet(settings.token_key.encode()).decrypt(a['refresh_token_encrypted'].encode()) == b'new-token'


def test_callback_started_before_personal_deletion_cannot_restore_consent(pilot_app, monkeypatch):
    db = pilot_app.state.db
    scopes = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'signed', 'refresh_token': 'new-token'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'name': 'Owner Pilot',
                        'owner_hash': digest('owner-hash'), 'scopes': scopes})
    monkeypatch.setattr(sso, 'character_affiliation', lambda *_: (CORP, int(time.time()) + 3600))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        start = owner.post('/api/auth/start', json={'purpose': 'link'}, headers=csrf(owner)).json()
        params = parse_qs(urlparse(start['url']).query)
        assert owner.delete(f'/api/me/characters/{PILOT}/personal', headers=csrf(owner)).status_code == 200
        callback = owner.get('/api/auth/callback', params={'state': params['state'][0], 'code': 'signed'}, follow_redirects=False)
        assert callback.headers['location'] == '/?auth=failed'
        with db.connection() as conn:
            assert not conn.execute('SELECT 1 FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()
            assert not conn.execute('SELECT 1 FROM pilot_history WHERE character_id=?', (PILOT,)).fetchone()
        # A new, deliberate authorization after deletion can be accepted.
        time.sleep(.005)
        start = owner.post('/api/auth/start', json={'purpose': 'link'}, headers=csrf(owner)).json()
        params = parse_qs(urlparse(start['url']).query)
        callback = owner.get('/api/auth/callback', params={'state': params['state'][0], 'code': 'signed'}, follow_redirects=False)
        assert callback.headers['location'] == '/?auth=linked'
        assert owner.get(f'/api/pilots/{PILOT}').json()['authorized']


def test_login_started_before_last_unlink_cannot_recreate_account(pilot_app, monkeypatch):
    db = pilot_app.state.db
    scopes = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'signed', 'refresh_token': 'new-token'})
    monkeypatch.setattr(sso, 'validate_access_token', lambda *_: {'character_id': PILOT, 'name': 'Owner Pilot',
                        'owner_hash': digest('owner-hash'), 'scopes': scopes})
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        start = owner.post('/api/auth/start', json={'purpose': 'login'}).json()
        params = parse_qs(urlparse(start['url']).query)
        assert owner.delete(f'/api/me/characters/{PILOT}', headers=csrf(owner)).status_code == 200
        callback = owner.get('/api/auth/callback', params={'state': params['state'][0], 'code': 'signed'}, follow_redirects=False)
        assert callback.headers['location'] == '/?auth=failed'
    with db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM characters WHERE id=?', (PILOT,)).fetchone()
        assert not conn.execute('SELECT 1 FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()


def test_personal_only_role_has_discoverable_directory_without_roster_access(pilot_app):
    db = pilot_app.state.db
    # Remove the reader's normal roster grant; a personal category remains independent.
    with db.connection() as conn:
        conn.execute("DELETE FROM role_assignments WHERE user_id='reader'")
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        assert {item['id'] for item in reader.get('/api/pilots').json()['items']} == {80000002}
        assign(pilot_app, user='reader', category='pilot_finance')
        directory = reader.get('/api/pilots').json()
        assert directory['total'] == 2
        assert {item['id'] for item in directory['items']} == {PILOT, 80000002}
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').status_code == 200
        assert reader.get(f'/api/corporations/{CORP}/records/members').status_code == 403
        first = reader.get('/api/pilots?limit=1').json()
        second = reader.get('/api/pilots?limit=1&offset=1').json()
        assert first['total'] == second['total'] == 2 and first['items'][0]['id'] != second['items'][0]['id']
        with db.connection() as conn:
            conn.execute('UPDATE pilot_authorizations SET corporation_checked_at=? WHERE character_id=?', (int(time.time()) - 7201, PILOT))
        assert {item['id'] for item in reader.get('/api/pilots').json()['items']} == {80000002}
        with db.connection() as conn:
            conn.execute('UPDATE pilot_authorizations SET corporation_checked_at=? WHERE character_id=?', (int(time.time()), PILOT))
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader'")
        assert {item['id'] for item in reader.get('/api/pilots').json()['items']} == {80000002}


def test_waiting_for_snapshot_lock_rechecks_session_before_personal_read(pilot_app):
    assign(pilot_app)
    holding, release = threading.Event(), threading.Event()
    def holder():
        with sso.snapshot_lock(PILOT):
            holding.set()
            assert release.wait(5)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        headers = csrf(reader)
        locked = pool.submit(holder)
        assert holding.wait(5)
        pending = pool.submit(reader.get, f'/api/pilots/{PILOT}/data/journal')
        time.sleep(.05)
        assert not pending.done()
        assert reader.post('/api/auth/logout', headers=headers).status_code == 200
        release.set(); locked.result(timeout=5)
        result = pending.result(timeout=5)
        assert result.status_code == 401 and 'private memo' not in result.text


def test_scoped_callback_rechecks_initiating_session_after_wait(pilot_app, monkeypatch):
    holding, released, validated = threading.Event(), threading.Event(), threading.Event()
    scopes = sorted(set(PILOT_SCOPES) | set(MODULE_SCOPES.values()))
    monkeypatch.setattr(sso, 'exchange_code', lambda *_: {'access_token': 'signed', 'refresh_token': 'new-token'})
    def validate(*_):
        validated.set()
        return {'character_id': PILOT, 'name': 'Owner Pilot', 'owner_hash': digest('owner-hash'), 'scopes': scopes}
    monkeypatch.setattr(sso, 'validate_access_token', validate)
    def holder():
        with sso.source_lock(PILOT):
            holding.set()
            assert released.wait(5)
    with TestClient(pilot_app, base_url='https://example.test') as owner, ThreadPoolExecutor() as pool:
        switch_session(owner, pilot_app, 'owner')
        headers = csrf(owner)
        start = owner.post('/api/auth/start', json={'purpose': 'link'}, headers=headers).json()
        params = parse_qs(urlparse(start['url']).query)
        locked = pool.submit(holder)
        assert holding.wait(5)
        callback = pool.submit(owner.get, '/api/auth/callback', params={'state': params['state'][0], 'code': 'signed'}, follow_redirects=False)
        assert validated.wait(5)
        assert owner.post('/api/auth/logout', headers=headers).status_code == 200
        released.set(); locked.result(timeout=5)
        assert callback.result(timeout=5).headers['location'] == '/?auth=failed'
    with pilot_app.state.db.connection() as conn:
        assert conn.execute('SELECT state FROM pilot_authorizations WHERE character_id=?', (PILOT,)).fetchone()[0] == 'reauthorize'


def test_forbidden_snapshot_remains_hidden_after_later_transient_failure(pilot_app):
    assign(pilot_app)
    db, settings = pilot_app.state.db, pilot_app.state.settings
    module = PILOT_MODULES['wallet']
    pilot_sync._set_error(db, PILOT, module, sso.ExternalError('denied', status=403))
    pilot_sync._set_error(db, PILOT, module, sso.ExternalError('temporary outage'))
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        result = reader.get(f'/api/pilots/{PILOT}/data/wallet').json()
        assert result['status'] == 'forbidden' and result['items'] is None
        # A new successful authorized response is what reopens the section.
        pilot_sync._save_snapshot(db, settings, PILOT, module, 1234.5, True, '', 0, None, int(time.time()))
        assert reader.get(f'/api/pilots/{PILOT}/data/wallet').json()['items'] == 1234.5


def test_personal_data_rechecks_role_after_slow_decryption(pilot_app, monkeypatch):
    from backend import pilots
    assign(pilot_app)
    entered, release = threading.Event(), threading.Event()
    original = pilots.decrypt_json
    def slow_decrypt(*args):
        result = original(*args)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(pilots, 'decrypt_json', slow_decrypt)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.get, f'/api/pilots/{PILOT}/data/journal')
        assert entered.wait(5)
        with pilot_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test' AND corporation_id=?", (CORP,))
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 404 and 'private memo' not in response.text


def test_personal_data_rechecks_session_after_slow_decryption(pilot_app, monkeypatch):
    from backend import pilots
    assign(pilot_app)
    entered, release = threading.Event(), threading.Event()
    original = pilots.decrypt_json
    def slow_decrypt(*args):
        result = original(*args)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(pilots, 'decrypt_json', slow_decrypt)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        headers = csrf(reader)
        future = pool.submit(reader.get, f'/api/pilots/{PILOT}/data/journal')
        assert entered.wait(5)
        assert reader.post('/api/auth/logout', headers=headers).status_code == 200
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 401 and 'private memo' not in response.text


def test_cached_snapshot_and_mail_are_available_while_esi_collector_is_busy(pilot_app):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    body = {'subject': 'cached subject', 'body': 'cached private body', 'metadata': {}}
    with db.connection() as conn:
        conn.execute('INSERT INTO pilot_mail_bodies(character_id,mail_id,data_encrypted,last_success) VALUES(?,?,?,?)',
                     (PILOT, 55, pilot_sync.encrypt_json(settings, body), int(time.time())))
    holding, release = threading.Event(), threading.Event()
    def busy_collector():
        with sso.source_lock(PILOT):
            holding.set()
            assert release.wait(5)
    with TestClient(pilot_app, base_url='https://example.test') as owner, ThreadPoolExecutor() as pool:
        switch_session(owner, pilot_app, 'owner')
        job = pool.submit(busy_collector)
        assert holding.wait(5)
        try:
            profile = pool.submit(owner.get, f'/api/pilots/{PILOT}')
            data = pool.submit(owner.get, f'/api/pilots/{PILOT}/data/journal')
            mail = pool.submit(owner.post, f'/api/pilots/{PILOT}/mail/55', headers=csrf(owner))
            assert profile.result(timeout=2).status_code == 200
            assert data.result(timeout=2).json()['items'][0]['description'] == 'private memo'
            assert mail.result(timeout=2).json()['body'] == 'cached private body'
        finally:
            release.set()
            job.result(timeout=5)


def test_deleting_personal_data_serializes_with_cached_read(pilot_app, monkeypatch):
    from backend import pilots
    entered, release = threading.Event(), threading.Event()
    original = pilots.decrypt_json
    def slow_decrypt(*args):
        result = original(*args)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(pilots, 'decrypt_json', slow_decrypt)
    with TestClient(pilot_app, base_url='https://example.test') as owner, ThreadPoolExecutor() as pool:
        switch_session(owner, pilot_app, 'owner')
        headers = csrf(owner)
        reading = pool.submit(owner.get, f'/api/pilots/{PILOT}/data/journal')
        assert entered.wait(5)
        removing = pool.submit(owner.delete, f'/api/me/characters/{PILOT}/personal', headers=headers)
        time.sleep(.05)
        assert not removing.done()
        release.set()
        assert reading.result(timeout=5).status_code == 200
        assert removing.result(timeout=5).status_code == 200
        assert owner.get(f'/api/pilots/{PILOT}/data/journal').status_code == 403


def test_name_enrichment_only_follows_authorized_read_and_is_purged_on_removal(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    pilot_sync._save_snapshot(db, settings, PILOT, PILOT_MODULES['assets'],
                              [{'item_id': 9999999, 'type_id': 34, 'quantity': 7}], True, '', 0, None, int(time.time()))
    resolver = pilot_app.state.names
    calls = []
    monkeypatch.setattr(sso, 'request_json', lambda _method, _url, **kwargs: (
        calls.append(kwargs['json_body']) or [{'id': 34, 'category': 'inventory_type', 'name': 'Тритан'}], {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(owner, pilot_app, 'owner')
        switch_session(reader, pilot_app, 'reader')
        assert reader.get(f'/api/pilots/{PILOT}/data/assets').status_code == 404
        assert not resolver._queue  # No lookup for a refused viewer.
        first = owner.get(f'/api/pilots/{PILOT}/data/assets').json()
        assert first['items'][0]['type_id'] == 34 and first['names_pending']
        assert not calls
        assert resolver.run_once()
        assert calls == [[34]]  # Never send the private item ID.
        second = owner.get(f'/api/pilots/{PILOT}/data/assets').json()
        assert second['names']['type_id:34'] == 'Тритан' and not second['names_pending']
        assert owner.delete(f'/api/me/characters/{PILOT}/personal', headers=csrf(owner)).status_code == 200
        with db.connection() as conn:
            assert not conn.execute('SELECT 1 FROM eve_public_names').fetchone()
        assert not resolver._queue


def test_personal_read_rechecks_role_after_slow_name_enrichment(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_assets')
    db, settings = pilot_app.state.db, pilot_app.state.settings
    pilot_sync._save_snapshot(db, settings, PILOT, PILOT_MODULES['assets'],
                              [{'item_id': 999, 'type_id': 34, 'quantity': 7}], True, '', 0, None, int(time.time()))
    entered, release = threading.Event(), threading.Event()
    original = pilot_app.state.names.for_payload
    def slow_names(value):
        result = original(value)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(pilot_app.state.names, 'for_payload', slow_names)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        reading = pool.submit(reader.get, f'/api/pilots/{PILOT}/data/assets')
        assert entered.wait(5)
        with db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test'")
        release.set()
        response = reading.result(timeout=5)
        assert response.status_code == 404 and 'quantity' not in response.text
