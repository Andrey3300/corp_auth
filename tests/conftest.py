from __future__ import annotations

import pytest
import pyotp
from cryptography.fernet import Fernet
from fastapi.responses import Response
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from backend.security import SESSION_COOKIE, create_session


def make_settings(path, *, mode='demo', admin_id='90000001', bot_token='', channel_id=''):
    return Settings(
        mode=mode, database_path=str(path), session_secret='s' * 48,
        token_key=Fernet.generate_key().decode(), client_id='test-client' if mode == 'live' else '',
        public_base_url='https://example.test' if mode == 'live' else '',
        redirect_uri='https://example.test/api/auth/callback' if mode == 'live' else '',
        admin_character_id=admin_id if mode == 'live' else '',
        admin_totp_secret=pyotp.random_base32() if mode == 'live' else '',
        discord_bot_token=bot_token, discord_channel_id=channel_id,
        user_agent='Korpus test (test@example.test)', start_worker=False,
    )


@pytest.fixture
def demo_app(tmp_path):
    return create_app(make_settings(tmp_path / 'demo.sqlite3'))


@pytest.fixture
def live_app(tmp_path):
    return create_app(make_settings(tmp_path / 'live.sqlite3', mode='live'))


@pytest.fixture
def admin(demo_app):
    with TestClient(demo_app) as client:
        assert client.post('/api/demo/login').status_code == 200
        yield client


def switch_session(client, app, user_id):
    """Issue an ordinary session without going through an external OAuth provider."""
    response = Response()
    create_session(app.state.db, app.state.settings, response, user_id)
    from http.cookies import SimpleCookie
    parsed = SimpleCookie()
    parsed.load(response.headers['set-cookie'])
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, parsed[SESSION_COOKIE].value)


def csrf(client):
    return {'X-CSRF-Token': client.get('/api/session').json()['csrf']}
