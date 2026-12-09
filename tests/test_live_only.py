from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.config import Settings
from backend.constants import APP_BUILD, APP_REVISION
from tests.conftest import make_settings


ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize('old_mode', ['', 'live', 'demo', 'anything'])
def test_old_mode_setting_never_changes_live_configuration(monkeypatch, tmp_path, old_mode):
    monkeypatch.setenv('APP_MODE', old_mode)
    monkeypatch.setenv('DATABASE_PATH', '')
    settings = Settings.from_env()
    assert settings.mode == 'live'
    assert Path(settings.database_path).name == 'live.sqlite3'
    assert settings.sso_configured
    assert not hasattr(settings, 'demo')


def test_missing_live_secrets_fail_before_creating_a_database(monkeypatch, tmp_path):
    path = tmp_path / 'must-not-be-created.sqlite3'
    monkeypatch.setenv('DATABASE_PATH', str(path))
    monkeypatch.setenv('APP_MODE', 'demo')
    monkeypatch.setenv('EVE_TOKEN_KEY', '')
    monkeypatch.setenv('APP_SESSION_SECRET', '')
    with pytest.raises(RuntimeError, match='EVE_TOKEN_KEY'):
        Settings.from_env()
    assert not path.exists()


def test_asgi_import_without_configuration_does_not_start_another_mode(tmp_path):
    shutil.copytree(ROOT / 'backend', tmp_path / 'backend', ignore=shutil.ignore_patterns('__pycache__'))
    env = dict(os.environ)
    for key in ('DATABASE_PATH', 'APP_SESSION_SECRET', 'EVE_TOKEN_KEY', 'EVE_CLIENT_ID',
                'PUBLIC_BASE_URL', 'EVE_REDIRECT_URI', 'SUPERADMIN_CHARACTER_ID',
                'SUPERADMIN_TOTP_SECRET', 'ESI_USER_AGENT', 'DISABLE_WORKER',
                'DISCORD_BOT_TOKEN', 'DISCORD_CHANNEL_ID', 'ALLOW_INSECURE_LOCAL'):
        env.pop(key, None)
    env.update(APP_MODE='demo', PYTHONPATH=str(tmp_path))
    result = subprocess.run([sys.executable, '-c', 'import backend.main'], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert 'EVE_TOKEN_KEY' in result.stderr
    assert not (tmp_path / 'data').exists()
    assert not (tmp_path / 'backend' / 'demo.py').exists()


@pytest.mark.parametrize('marker,legacy_user', [('demo', False), (None, True), ('live', True), ('unknown', False)])
def test_existing_incompatible_database_is_rejected_before_migration(tmp_path, marker, legacy_user):
    path = tmp_path / 'preserved.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        if marker:
            conn.execute('INSERT INTO app_metadata VALUES(?,?)', ('mode', marker))
        conn.execute('CREATE TABLE users(id TEXT PRIMARY KEY, created_at INTEGER NOT NULL)')
        if legacy_user:
            conn.execute("INSERT INTO users VALUES('demo-user', 123)")
        conn.execute('CREATE TABLE important(value TEXT)')
        conn.execute("INSERT INTO important VALUES('preserve me')")
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match='не live-база'):
        main.create_app(make_settings(path))
    assert path.read_bytes() == before
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT value FROM important').fetchone()[0] == 'preserve me'
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='characters'").fetchone()


def test_existing_live_database_and_snapshot_survive_restart(tmp_path):
    settings = make_settings(tmp_path / 'live.sqlite3')
    app = main.create_app(settings)
    with app.state.db.connection() as conn:
        now = int(time.time())
        conn.execute('INSERT INTO users(id,created_at) VALUES(?,?)', ('existing-user', now))
        conn.execute('INSERT INTO characters(id,user_id,name,owner_hash,is_primary,created_at) VALUES(?,?,?,?,?,?)',
                     (90000001, 'existing-user', 'Existing pilot', 'verified-owner-hash', 1, now))
        conn.execute('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)', (1001, 'Existing corp', 'OLD', now))
        conn.execute('INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,?,?)',
                     (90000001, 1001, 'encrypted-sentinel', '["scope"]', 'ready', now))
        conn.execute('INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(?,?,?,?,?)',
                     (1001, 'contracts', '7', '{"contract_id":7}', now))
        conn.execute('INSERT INTO sync_states(corporation_id,module,status,last_success,next_allowed_at,last_snapshot_count) VALUES(?,?,?,?,?,?)',
                     (1001, 'contracts', 'ok', now, now + 900, 1))
    restarted = main.create_app(settings)
    with restarted.state.db.connection() as conn:
        assert conn.execute('SELECT name FROM corporations WHERE id=1001').fetchone()['name'] == 'Existing corp'
        assert conn.execute('SELECT refresh_token_encrypted FROM sources WHERE character_id=90000001').fetchone()['refresh_token_encrypted'] == 'encrypted-sentinel'
        assert conn.execute('SELECT record_id FROM records').fetchone()['record_id'] == '7'
        state = conn.execute("SELECT * FROM sync_states WHERE module='contracts'").fetchone()
        assert state['last_snapshot_count'] == 1 and state['next_allowed_at'] == now + 900
        assert conn.execute('SELECT COUNT(*) n FROM users').fetchone()['n'] == 1


def test_unpadded_fernet_key_starts_with_existing_encrypted_data(tmp_path):
    from cryptography.fernet import Fernet

    settings = make_settings(tmp_path / 'saved.sqlite3')
    original = main.create_app(settings)
    cipher = Fernet(settings.token_key.encode())
    encrypted = cipher.encrypt(b'synthetic private snapshot').decode()
    with original.state.db.connection() as conn:
        conn.execute("INSERT INTO users(id,created_at) VALUES('u',1)")
        conn.execute("INSERT INTO characters(id,user_id,name,created_at) VALUES(7,'u','Test pilot',1)")
        conn.execute("INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(7,?,'[]','ready',1)", (encrypted,))
        conn.execute("INSERT INTO pilot_snapshots(character_id,module,status,data_encrypted,complete) VALUES(7,'assets','ok',?,1)", (encrypted,))
    unpadded = replace(settings, token_key=settings.token_key.rstrip('='))
    restarted = main.create_app(unpadded)
    with restarted.state.db.connection() as conn:
        row = conn.execute('SELECT data_encrypted FROM pilot_snapshots WHERE character_id=7').fetchone()
        assert row['data_encrypted'] == encrypted
        assert Fernet(unpadded.token_key.encode()).decrypt(row['data_encrypted'].encode()) == b'synthetic private snapshot'
        assert conn.execute('SELECT refresh_token_encrypted FROM pilot_authorizations WHERE character_id=7').fetchone()[0] == encrypted
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_name_cache_setup_failure_does_not_migrate_existing_database(tmp_path, monkeypatch):
    path = tmp_path / 'saved.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        conn.execute("INSERT INTO app_metadata VALUES('mode','live')")
        conn.execute('CREATE TABLE important(value TEXT NOT NULL)')
        conn.execute("INSERT INTO important VALUES('preserve me')")
    before = path.read_bytes()

    def fail_resolver(*_args):
        raise ValueError('synthetic name setup failure')

    monkeypatch.setattr(main, 'NameResolver', fail_resolver)
    with pytest.raises(ValueError, match='synthetic name setup failure'):
        main.create_app(make_settings(path))
    assert path.read_bytes() == before
    assert not path.with_name(path.name + '-wal').exists()


def test_old_or_missing_frontend_is_not_served(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'ROOT', tmp_path)
    app = main.create_app(make_settings(tmp_path / 'db.sqlite3'))
    with TestClient(app) as client:
        assert client.get('/').status_code == 503
        dist = tmp_path / 'frontend' / 'dist'
        (dist / 'assets').mkdir(parents=True)
        (dist / 'assets' / 'old.js').write_text('old bundle')
        (dist / 'index.html').write_text('<html>old frontend</html>')
        assert client.get('/').status_code == 503
        assert client.get('/assets/old.js').status_code == 503
        (dist / 'index.html').write_text(f'<meta name="korpus-build" content="{APP_BUILD}" />')
        assert client.get('/').status_code == 200
        assert client.get('/assets/old.js').status_code == 200
        health = client.get('/api/health').json()
        assert health['build'] == APP_BUILD
        assert health['revision'] == APP_REVISION
        assert client.get('/api/session').json()['revision'] == APP_REVISION


def test_backend_and_frontend_build_markers_match():
    source = (ROOT / 'frontend' / 'src' / 'backendCompatibility.js').read_text(encoding='utf-8')
    index = (ROOT / 'frontend' / 'index.html').read_text(encoding='utf-8')
    assert f"EXPECTED_BUILD = '{APP_BUILD}'" in source
    assert f'<meta name="korpus-build" content="{APP_BUILD}"' in index


def test_existing_database_preflight_handles_spaces_and_uri_characters(tmp_path):
    from backend.db import check_existing_database

    path = tmp_path / 'Корпорация 1' / 'копия #1.sqlite3'
    path.parent.mkdir()
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        conn.execute("INSERT INTO app_metadata VALUES('mode','live')")
    before = path.read_bytes()
    assert check_existing_database(str(path)) is True
    assert path.read_bytes() == before
