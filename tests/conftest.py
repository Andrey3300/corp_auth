from __future__ import annotations

import os
import tempfile

import pytest
import pyotp
from cryptography.fernet import Fernet
from fastapi.responses import Response

# Importing backend.main constructs its ASGI app. Isolate it from any real .env,
# database or Discord settings, and never start its worker in tests.
_TEST_PROCESS_DIR = tempfile.TemporaryDirectory(prefix='korpus-test-process-')
os.environ.update({
    'APP_MODE': 'live',
    'DATABASE_PATH': os.path.join(_TEST_PROCESS_DIR.name, 'import.sqlite3'),
    'APP_SESSION_SECRET': 'test-only-' + 's' * 48,
    'EVE_TOKEN_KEY': Fernet.generate_key().decode(),
    'EVE_CLIENT_ID': 'test-client',
    'PUBLIC_BASE_URL': 'https://example.test',
    'EVE_REDIRECT_URI': 'https://example.test/api/auth/callback',
    'SUPERADMIN_CHARACTER_ID': '90000001',
    'SUPERADMIN_TOTP_SECRET': pyotp.random_base32(),
    'ESI_USER_AGENT': 'Korpus test (test@example.test)',
    'DISCORD_BOT_TOKEN': '',
    'DISCORD_CHANNEL_ID': '',
    'DISABLE_WORKER': '1',
    'ALLOW_INSECURE_LOCAL': '0',
})

from backend.config import Settings
from backend.main import create_app
from backend.security import SESSION_COOKIE, create_session


def make_settings(path, *, admin_id='90000001', bot_token='', channel_id=''):
    return Settings(
        database_path=str(path), session_secret='s' * 48,
        token_key=Fernet.generate_key().decode(), client_id='test-client',
        public_base_url='https://example.test',
        redirect_uri='https://example.test/api/auth/callback',
        admin_character_id=admin_id,
        admin_totp_secret=pyotp.random_base32(),
        discord_bot_token=bot_token, discord_channel_id=channel_id,
        user_agent='Korpus test (test@example.test)', start_worker=False,
    )


@pytest.fixture
def live_app(tmp_path):
    return create_app(make_settings(tmp_path / 'live.sqlite3'))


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
