from __future__ import annotations

import base64
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

import jwt
import pyotp
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from backend import sso
from backend.constants import MEMBERS_SCOPE, WALLET_SCOPE
from backend.security import digest
from tests.conftest import csrf, switch_session


def _user(app, user_id='boss', char_id=90000001):
    with app.state.db.connection() as conn:
        conn.execute('INSERT INTO users(id,created_at) VALUES(?,?)', (user_id, int(time.time())))
        conn.execute('INSERT INTO characters(id,user_id,name,owner_hash,is_primary,created_at) VALUES(?,?,?,?,?,?)',
                     (char_id, user_id, 'Boss', digest(f'owner:{char_id}'), 1, int(time.time())))


def test_admin_mfa_required_codes_are_single_use(live_app):
    _user(live_app)
    with TestClient(live_app, base_url='https://example.test') as client:
        switch_session(client, live_app, 'boss')
        assert client.get('/api/session').json()['user']['needs_mfa']
        assert client.get('/api/admin/users').status_code == 403
        code = pyotp.TOTP(live_app.state.settings.admin_totp_secret).now()
        assert client.post('/api/auth/mfa', json={'code': code}).status_code == 403
        assert client.post('/api/auth/mfa', json={'code': code}, headers=csrf(client)).status_code == 200
        assert client.get('/api/admin/users').status_code == 200
        # A fresh session cannot reuse the same TOTP step.
        switch_session(client, live_app, 'boss')
        assert client.post('/api/auth/mfa', json={'code': code}, headers=csrf(client)).status_code == 401


def test_mfa_lockout_survives_creating_new_session(live_app):
    _user(live_app)
    totp = pyotp.TOTP(live_app.state.settings.admin_totp_secret)
    now = int(time.time())
    valid = {totp.at(now + i * totp.interval) for i in (-1, 0, 1)}
    bad = next(f'{n:06d}' for n in range(100) if f'{n:06d}' not in valid)
    with TestClient(live_app, base_url='https://example.test') as client:
        switch_session(client, live_app, 'boss')
        for _ in range(5):
            assert client.post('/api/auth/mfa', json={'code': bad}, headers=csrf(client)).status_code == 401
        switch_session(client, live_app, 'boss')
        assert client.post('/api/auth/mfa', json={'code': totp.now()}, headers=csrf(client)).status_code == 429


def test_signed_jwt_requires_signature_issuer_expiry_subject_and_both_audiences(live_app, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk.update({'kid': 'test-key', 'alg': 'RS256', 'use': 'sig'})
    monkeypatch.setattr(sso, 'get_jwks', lambda force=False: [jwk])
    settings = live_app.state.settings
    claims = {'sub': 'CHARACTER:EVE:1234567', 'iss': 'https://login.eveonline.com',
              'aud': ['EVE Online', settings.client_id], 'exp': int(time.time()) + 120,
              'name': 'Test Pilot', 'scp': [MEMBERS_SCOPE], 'owner': 'character-owner-example'}
    def signed(payload, signing_key=key):
        return jwt.encode(payload, signing_key, algorithm='RS256', headers={'kid': 'test-key'})
    verified = sso.validate_access_token(settings, signed(claims))
    assert verified['character_id'] == 1234567
    assert verified['owner_hash'] == digest(claims['owner'])
    invalid_claims = [
        {**claims, 'aud': ['EVE Online']}, {**claims, 'aud': ['test-client']},
        {**claims, 'iss': 'https://evil.example'}, {**claims, 'exp': int(time.time()) - 60},
        {**claims, 'sub': 'CHARACTER:EVE:-1'}, {**claims, 'scp': ['ok', 2]},
        {**claims, 'owner': ''}, {k: v for k, v in claims.items() if k != 'owner'},
    ]
    for invalid in invalid_claims:
        with pytest.raises(sso.ExternalError):
            sso.validate_access_token(settings, signed(invalid))
    with pytest.raises(sso.ExternalError):
        sso.validate_access_token(settings, signed(claims, other))
    with pytest.raises(sso.ExternalError):
        sso.validate_access_token(settings, jwt.encode(claims, 'test-only-secret-not-a-real-key-123456', algorithm='HS256', headers={'kid': 'test-key'}))


def _mock_sso(monkeypatch):
    def exchange(_settings, code, verifier):
        assert len(verifier) >= 43
        return {'access_token': code, 'refresh_token': 'sensitive-refresh-token'}
    monkeypatch.setattr(sso, 'exchange_code', exchange)
    monkeypatch.setattr(sso, 'validate_access_token', lambda settings, token: {
        'character_id': int(token), 'name': f'Pilot {token}', 'owner_hash': digest(f'owner:{token}'), 'scopes': [MEMBERS_SCOPE, WALLET_SCOPE]})
    monkeypatch.setattr(sso, 'character_profile', lambda settings, char_id: {
        'corporation_id': 987600001, 'corporation_name': 'Test Corp', 'ticker': 'TEST'})


def _start(client, purpose='login', modules=None):
    h = csrf(client) if purpose != 'login' else {}
    result = client.post('/api/auth/start', json={'purpose': purpose, 'modules': modules or []}, headers=h)
    assert result.status_code == 200, result.text
    url = urlparse(result.json()['url'])
    assert url.scheme == 'https' and url.netloc == 'login.eveonline.com'
    params = parse_qs(url.query)
    return params


def _callback(client, params, code):
    return client.get('/api/auth/callback', params={'state': params['state'][0], 'code': str(code)}, follow_redirects=False)


def test_oauth_pkce_state_binding_many_characters_and_no_account_merging(live_app, monkeypatch):
    _mock_sso(monkeypatch)
    with TestClient(live_app, base_url='https://example.test') as first, TestClient(live_app, base_url='https://example.test') as second:
        params = _start(first)
        assert params['code_challenge_method'] == ['S256']
        with live_app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM oauth_flows').fetchone()
            assert row['state_hash'] != params['state'][0]
            verifier = Fernet(live_app.state.settings.token_key.encode()).decrypt(row['verifier_encrypted'].encode()).decode()
            assert row['verifier_encrypted'] != verifier
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        assert params['code_challenge'] == [expected]
        callback = _callback(first, params, 80000001)
        assert callback.status_code == 303 and callback.headers['location'] == '/?auth=login'
        assert 'Secure' in callback.headers.get('set-cookie', '')
        first_user = first.get('/api/session').json()['user']['id']
        # Expired/consumed state cannot be reused.
        assert _callback(first, params, 80000001).headers['location'] == '/?auth=failed'
        for character in range(80000002, 80000014):
            assert _callback(first, _start(first, 'link'), character).headers['location'] == '/?auth=linked'
        assert len(first.get('/api/session').json()['characters']) == 13
        assert _callback(second, _start(second), 81000000).headers['location'] == '/?auth=login'
        assert second.get('/api/session').json()['user']['id'] != first_user
        assert _callback(second, _start(second, 'link'), 80000001).headers['location'] == '/?auth=failed'
        assert len(second.get('/api/session').json()['characters']) == 1
        with live_app.state.db.connection() as conn:
            assert conn.execute('SELECT user_id FROM characters WHERE id=?', (80000001,)).fetchone()['user_id'] == first_user


def test_oauth_wrong_state_and_cross_session_link_are_rejected(live_app, monkeypatch):
    _mock_sso(monkeypatch)
    with TestClient(live_app, base_url='https://example.test') as first, TestClient(live_app, base_url='https://example.test') as second:
        params = _start(first)
        assert first.get('/api/auth/callback', params={'state': 'wrong', 'code': '80000001'}, follow_redirects=False).headers['location'] == '/?auth=failed'
        assert not first.get('/api/session').json()['authenticated']
        assert _callback(first, _start(first), 80000001).headers['location'] == '/?auth=login'
        assert _callback(second, _start(second), 81000001).headers['location'] == '/?auth=login'
        params = _start(first, 'link')
        # Having a state value alone, without its browser cookie and matching session, is insufficient.
        assert _callback(second, params, 82000001).headers['location'] == '/?auth=failed'
        assert _callback(first, params, 82000001).headers['location'] == '/?auth=linked'


def test_source_uses_requested_scopes_and_encrypts_refresh_token(live_app, monkeypatch):
    _mock_sso(monkeypatch)
    _user(live_app)
    with TestClient(live_app, base_url='https://example.test') as client:
        switch_session(client, live_app, 'boss')
        code = pyotp.TOTP(live_app.state.settings.admin_totp_secret).now()
        assert client.post('/api/auth/mfa', json={'code': code}, headers=csrf(client)).status_code == 200
        params = _start(client, 'source', ['members', 'wallets'])
        assert set(params['scope'][0].split()) == {MEMBERS_SCOPE, WALLET_SCOPE}
        result = _callback(client, params, 90000001)
        assert result.headers['location'] == '/?auth=source'
        with live_app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM sources WHERE character_id=90000001').fetchone()
            assert row['refresh_token_encrypted'] != 'sensitive-refresh-token'
            assert Fernet(live_app.state.settings.token_key.encode()).decrypt(row['refresh_token_encrypted'].encode()).decode() == 'sensitive-refresh-token'
            assert set(json.loads(row['scopes'])) == {MEMBERS_SCOPE, WALLET_SCOPE}
        overview = client.get('/api/corporations/987600001/overview').text
        assert 'sensitive-refresh-token' not in overview
        assert 'refresh_token' not in overview


def test_simultaneous_link_never_assigns_character_to_two_users(live_app, monkeypatch):
    _mock_sso(monkeypatch)
    with TestClient(live_app, base_url='https://example.test') as first, TestClient(live_app, base_url='https://example.test') as second:
        _callback(first, _start(first), 81000001)
        _callback(second, _start(second), 81000002)
        p1, p2 = _start(first, 'link'), _start(second, 'link')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda t: _callback(*t).headers['location'], [(first, p1, 81000003), (second, p2, 81000003)]))
        assert sorted(results) == ['/?auth=failed', '/?auth=linked']
        with live_app.state.db.connection() as conn:
            assert conn.execute('SELECT COUNT(*) n FROM characters WHERE id=81000003').fetchone()['n'] == 1


def test_transferred_character_cannot_inherit_old_account_and_can_be_safely_unlinked(live_app, monkeypatch):
    _mock_sso(monkeypatch)
    transferred = {'changed': False}
    def validate(_settings, token):
        owner = 'new-owner' if token == '80000001' and transferred['changed'] else f'owner:{token}'
        return {'character_id': int(token), 'name': f'Pilot {token}', 'owner_hash': digest(owner), 'scopes': []}
    monkeypatch.setattr(sso, 'validate_access_token', validate)
    with TestClient(live_app, base_url='https://example.test') as old, TestClient(live_app, base_url='https://example.test') as new:
        assert _callback(old, _start(old), 80000001).headers['location'] == '/?auth=login'
        old_user = old.get('/api/session').json()['user']['id']
        assert _callback(old, _start(old, 'link'), 80000002).headers['location'] == '/?auth=linked'
        with live_app.state.db.connection() as conn:
            conn.execute('INSERT INTO corporations(id,name,created_at) VALUES(?,?,?)', (987600001, 'Test Corp', int(time.time())))
            conn.execute("INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,?,?)",
                         (80000001, 987600001, 'encrypted', '[]', 'ready', int(time.time())))
        transferred['changed'] = True
        assert _callback(new, _start(new), 80000001).headers['location'] == '/?auth=owner_changed'
        assert not new.get('/api/session').json()['authenticated']
        assert not old.get('/api/session').json()['authenticated']  # all old sessions revoked
        with live_app.state.db.connection() as conn:
            assert conn.execute('SELECT user_id FROM characters WHERE id=80000001').fetchone()['user_id'] == old_user
            assert conn.execute('SELECT state FROM sources WHERE character_id=80000001').fetchone()['state'] == 'reauthorize'
            assert conn.execute("SELECT 1 FROM audit_log WHERE action='character.owner_mismatch'").fetchone()
        # Previous owner may log in through another verified character and unlink it.
        assert _callback(old, _start(old), 80000002).headers['location'] == '/?auth=login'
        assert old.get('/api/session').json()['user']['id'] == old_user
        assert old.delete('/api/me/characters/80000001', headers=csrf(old)).status_code == 200
        assert _callback(new, _start(new), 80000001).headers['location'] == '/?auth=login'
        assert new.get('/api/session').json()['user']['id'] != old_user


def test_legacy_character_owner_is_not_silently_backfilled(live_app, monkeypatch):
    _mock_sso(monkeypatch)
    _user(live_app, user_id='legacy', char_id=80000001)
    with live_app.state.db.connection() as conn:
        conn.execute('UPDATE characters SET owner_hash=NULL WHERE id=80000001')
    with TestClient(live_app, base_url='https://example.test') as client:
        assert _callback(client, _start(client), 80000001).headers['location'] == '/?auth=owner_changed'
        assert not client.get('/api/session').json()['authenticated']
    with live_app.state.db.connection() as conn:
        assert conn.execute('SELECT owner_hash FROM characters WHERE id=80000001').fetchone()['owner_hash'] is None


def test_uppercase_https_still_sets_secure_cookie(tmp_path):
    from dataclasses import replace
    from tests.conftest import make_settings

    settings = replace(make_settings(tmp_path / 'secure.sqlite3', mode='live'),
                       public_base_url='HTTPS://example.test', redirect_uri='HTTPS://example.test/api/auth/callback')
    settings.validate()
    assert settings.secure_cookie


def test_old_live_database_revokes_sessions_and_migrates_without_assuming_owner(tmp_path):
    import sqlite3
    from tests.conftest import make_settings
    from backend.main import create_app

    path = tmp_path / 'old.sqlite3'
    conn = sqlite3.connect(path)
    conn.executescript('''
        CREATE TABLE users (id TEXT PRIMARY KEY, created_at INTEGER NOT NULL);
        CREATE TABLE characters (id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
            corporation_id INTEGER, corporation_name TEXT, is_primary INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
        CREATE TABLE sessions (id_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires_at INTEGER NOT NULL, mfa_at INTEGER);
        INSERT INTO users VALUES ('old-user', 1);
        INSERT INTO characters (id,user_id,name,is_primary,created_at) VALUES (123,'old-user','Pilot',1,1);
        INSERT INTO sessions VALUES ('old-session','old-user',9999999999,NULL);
    ''')
    conn.close()
    app = create_app(make_settings(path, mode='live'))
    with app.state.db.connection() as conn:
        assert conn.execute('SELECT owner_hash FROM characters WHERE id=123').fetchone()['owner_hash'] is None
        assert conn.execute('SELECT COUNT(*) n FROM sessions').fetchone()['n'] == 0
