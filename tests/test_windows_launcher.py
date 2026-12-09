"""Safety checks for the loopback-only public-test launcher (no real secrets)."""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pyotp
from cryptography.fernet import Fernet

from backend.constants import APP_BUILD, APP_REVISION


ROOT = Path(__file__).resolve().parent.parent


def copy_launcher_and_backend(tmp_path):
    shutil.copytree(ROOT / 'backend', tmp_path / 'backend', ignore=shutil.ignore_patterns('__pycache__'))
    target = tmp_path / 'deploy' / 'windows'
    target.mkdir(parents=True)
    shutil.copy2(ROOT / 'deploy' / 'windows' / 'run_live.py', target / 'run_live.py')
    dist = tmp_path / 'frontend' / 'dist'
    dist.mkdir(parents=True)
    shutil.copy2(ROOT / 'frontend' / 'index.html', dist / 'index.html')
    return target / 'run_live.py'


def run_check(launcher, *, env=None, args=()):
    return subprocess.run([sys.executable, str(launcher), '--check', *args], cwd=launcher.parent,
                          env=dict(os.environ, **(env or {})), capture_output=True, text=True, timeout=20)


def env_text(**overrides):
    values = {
        'APP_MODE': 'live',
        'APP_SESSION_SECRET': 'test-session-' + 's' * 40,
        'EVE_TOKEN_KEY': Fernet.generate_key().decode(),
        'EVE_CLIENT_ID': 'test-client',
        'PUBLIC_BASE_URL': 'https://corp.example.com',
        'EVE_REDIRECT_URI': 'https://corp.example.com/api/auth/callback',
        'SUPERADMIN_CHARACTER_ID': '12345678',
        'SUPERADMIN_TOTP_SECRET': pyotp.random_base32(),
        'ESI_USER_AGENT': 'Korpus-Test/0.1 (test@example.com)',
    }
    values.update(overrides)
    return ''.join(f'{key}={value}\n' for key, value in values.items())


def test_launcher_requires_dotenv_and_ignores_the_obsolete_mode_setting(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    assert run_check(launcher).returncode != 0
    # An old APP_MODE value cannot select a different app; valid live settings
    # still work without forcing the user to edit a preserved .env.
    (tmp_path / '.env').write_text(env_text(APP_MODE='demo'), encoding='utf-8')
    result = run_check(launcher, env={'APP_MODE': 'live'})
    assert result.returncode == 0, result.stderr
    assert APP_BUILD in result.stdout
    assert APP_REVISION in result.stdout
    # Ignoring the old value never fills in absent live credentials.
    (tmp_path / '.env').write_text('APP_MODE=demo\n', encoding='utf-8')
    result = run_check(launcher)
    assert result.returncode != 0
    assert 'EVE_TOKEN_KEY' in result.stderr


def test_launcher_uses_dotenv_not_inherited_settings_or_worker_flags(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    text = env_text()
    (tmp_path / '.env').write_text(text, encoding='utf-8')
    result = run_check(launcher, env={
        'APP_MODE': 'demo', 'DISABLE_WORKER': '1', 'ALLOW_INSECURE_LOCAL': '1',
        'EVE_TOKEN_KEY': 'invalid-key', 'PUBLIC_BASE_URL': 'http://localhost:8000',
        'EVE_REDIRECT_URI': 'http://localhost:8000/api/auth/callback',
    })
    assert result.returncode == 0, result.stderr
    assert 'не проверяются' in result.stdout
    # Even successful diagnostics must not echo the generated test credentials.
    for line in text.splitlines():
        key, value = line.split('=', 1)
        if key in ('APP_SESSION_SECRET', 'EVE_TOKEN_KEY', 'SUPERADMIN_TOTP_SECRET'):
            assert value not in result.stdout + result.stderr


def test_launcher_extension_opt_in_comes_only_from_dotenv(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    # Inspect Settings at the point the launcher starts the server. A stale
    # PowerShell environment must not silently enable additional scopes or data.
    stub = '''
import runpy, sys, types
launcher, expected = sys.argv[1], sys.argv[2] == "1"
uvicorn = types.ModuleType("uvicorn")
def run(*args, **kwargs):
    from backend.config import Settings
    settings = Settings.from_env()
    assert settings.pilot_data_enabled is expected
    assert settings.corporate_extended_enabled is expected
    print("EXPECTED_FLAGS")
uvicorn.run = run
sys.modules["uvicorn"] = uvicorn
sys.argv = [launcher]
runpy.run_path(launcher, run_name="__main__")
'''
    for configured, inherited, expected in ((None, '1', '0'), ('0', '1', '0'), ('1', '0', '1')):
        overrides = {} if configured is None else {
            'PILOT_DATA_ENABLED': configured, 'CORPORATE_EXTENDED_ENABLED': configured,
        }
        (tmp_path / '.env').write_text(env_text(**overrides), encoding='utf-8')
        result = subprocess.run([sys.executable, '-c', stub, str(launcher), expected],
                                cwd=launcher.parent, env=dict(os.environ, PILOT_DATA_ENABLED=inherited,
                                                              CORPORATE_EXTENDED_ENABLED=inherited),
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        assert 'EXPECTED_FLAGS' in result.stdout


def test_launcher_starts_one_loopback_worker_without_access_logs(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    (tmp_path / '.env').write_text(env_text(), encoding='utf-8')
    # Replace only the actual server start; validate the complete launch arguments.
    stub = '''
import runpy, sys, types
launcher, expected_port, args = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
uvicorn = types.ModuleType("uvicorn")
def run(app, *, host, port, workers, access_log):
    assert app == "backend.main:app"
    assert (host, port, workers, access_log) == ("127.0.0.1", expected_port, 1, False)
    print("EXPECTED_LAUNCH")
uvicorn.run = run
sys.modules["uvicorn"] = uvicorn
sys.argv = [launcher, *args]
runpy.run_path(launcher, run_name="__main__")
'''
    for expected_port, args in ((3000, ()), (3000, ('--port', '3000')), (8000, ('--port', '8000'))):
        result = subprocess.run([sys.executable, '-c', stub, str(launcher), str(expected_port), *args],
                                cwd=launcher.parent, env=dict(os.environ, APP_MODE='demo'),
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        assert 'EXPECTED_LAUNCH' in result.stdout
        assert f'127.0.0.1:{expected_port}' in result.stdout


def test_launcher_checks_port_range(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    (tmp_path / '.env').write_text(env_text(), encoding='utf-8')
    assert run_check(launcher, args=('--port', '3000')).returncode == 0
    for port in ('0', '65536', '-1', 'not-a-number'):
        result = run_check(launcher, args=('--port', port))
        assert result.returncode != 0
        assert 'порт должен быть числом от 1 до 65535' in result.stderr


def test_launcher_refuses_insecure_or_local_config_and_disabled_worker(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    for values in (
        {'PUBLIC_BASE_URL': 'http://localhost:8000',
         'EVE_REDIRECT_URI': 'http://localhost:8000/api/auth/callback', 'ALLOW_INSECURE_LOCAL': '1'},
        {'PUBLIC_BASE_URL': 'https://127.0.0.1', 'EVE_REDIRECT_URI': 'https://127.0.0.1/api/auth/callback'},
        {'PUBLIC_BASE_URL': 'https://korpus.example.invalid', 'EVE_REDIRECT_URI': 'https://korpus.example.invalid/api/auth/callback'},
        {'DISABLE_WORKER': '1'},
        {'ALLOW_INSECURE_LOCAL': '1'},
    ):
        (tmp_path / '.env').write_text(env_text(**values), encoding='utf-8')
        result = run_check(launcher)
        assert result.returncode != 0, values


def test_launcher_detects_missing_old_or_matching_frontend(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    (tmp_path / '.env').write_text(env_text(), encoding='utf-8')
    index = tmp_path / 'frontend' / 'dist' / 'index.html'
    index.unlink()
    result = run_check(launcher)
    assert result.returncode != 0 and 'Интерфейс не собран' in result.stderr
    index.write_text('<html>old frontend</html>', encoding='utf-8')
    result = run_check(launcher)
    assert result.returncode != 0 and 'другой версии' in result.stderr
    shutil.copy2(ROOT / 'frontend' / 'index.html', index)
    assert run_check(launcher).returncode == 0


def test_launcher_requires_the_existing_live_database_for_updates(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    (tmp_path / '.env').write_text(env_text(DATABASE_PATH='data/live.sqlite3'), encoding='utf-8')
    result = run_check(launcher, args=('--require-existing-db',))
    assert result.returncode != 0 and 'база не найдена' in result.stderr
    path = tmp_path / 'data' / 'live.sqlite3'
    assert not path.exists()  # The preflight does not create or replace a database.
    path.parent.mkdir()
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        conn.execute("INSERT INTO app_metadata VALUES('mode','live')")
    result = run_check(launcher, args=('--require-existing-db',))
    assert result.returncode == 0, result.stderr
    assert 'База: найдена' in result.stdout


def test_launcher_unpadded_key_constructs_the_real_app_without_changing_the_secret(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    key = Fernet.generate_key().decode().rstrip('=')
    (tmp_path / '.env').write_text(env_text(EVE_TOKEN_KEY=key, DATABASE_PATH='saved.sqlite3'), encoding='utf-8')
    path = tmp_path / 'saved.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        conn.execute("INSERT INTO app_metadata VALUES('mode','live')")
        conn.execute('CREATE TABLE important(value TEXT NOT NULL)')
        conn.execute("INSERT INTO important VALUES('preserve me')")
    before = path.read_bytes()
    checked = run_check(launcher, args=('--require-existing-db',))
    assert checked.returncode == 0, checked.stderr
    assert APP_REVISION in checked.stdout
    assert key not in checked.stdout + checked.stderr
    assert path.read_bytes() == before  # Preflight never migrates a database.

    # Replace only the socket server. The launcher imports and constructs the
    # real ASGI application, as Uvicorn would, then exercise its health route.
    stub = '''
import runpy, sys, types
launcher = sys.argv[1]
uvicorn = types.ModuleType("uvicorn")
def run(*args, **kwargs):
    from backend.constants import APP_BUILD, APP_REVISION
    from backend.main import app
    from fastapi.testclient import TestClient
    with TestClient(app) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json()["build"] == APP_BUILD
        assert response.json()["revision"] == APP_REVISION
    print("ACTUAL_APP_STARTED")
uvicorn.run = run
sys.modules["uvicorn"] = uvicorn
sys.argv = [launcher, "--require-existing-db"]
runpy.run_path(launcher, run_name="__main__")
'''
    result = subprocess.run([sys.executable, '-c', stub, str(launcher)], cwd=tmp_path,
                            env=dict(os.environ), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert 'ACTUAL_APP_STARTED' in result.stdout
    assert key not in result.stdout + result.stderr
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT value FROM important').fetchone()[0] == 'preserve me'
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_launcher_serves_health_with_unpadded_key_and_existing_database(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    key = Fernet.generate_key().decode().rstrip('=')
    (tmp_path / '.env').write_text(env_text(EVE_TOKEN_KEY=key, DATABASE_PATH='saved.sqlite3'), encoding='utf-8')
    path = tmp_path / 'saved.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        conn.execute("INSERT INTO app_metadata VALUES('mode','live')")
        conn.execute('CREATE TABLE important(value TEXT NOT NULL)')
        conn.execute("INSERT INTO important VALUES('preserve me')")
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([sys.executable, str(launcher), '--require-existing-db', '--port', str(port)],
                               cwd=tmp_path, env=dict(os.environ, PYTHONIOENCODING='utf-8'),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8')
    health = None
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and process.poll() is None:
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=0.5)
            try:
                connection.request('GET', '/api/health')
                response = connection.getresponse()
                if response.status == 200:
                    health = json.loads(response.read())
                    break
            except (http.client.HTTPException, OSError):
                pass
            finally:
                connection.close()
            time.sleep(0.05)
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            output, _ = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            output, _ = process.communicate(timeout=5)
    assert health is not None, output
    assert health == {'ok': True, 'mode': 'live', 'build': APP_BUILD, 'revision': APP_REVISION}
    assert key not in output
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT value FROM important').fetchone()[0] == 'preserve me'
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_launcher_preflight_exercises_name_crypto_without_disclosing_errors(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    (tmp_path / '.env').write_text(env_text(DATABASE_PATH='saved.sqlite3'), encoding='utf-8')
    path = tmp_path / 'saved.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        conn.execute("INSERT INTO app_metadata VALUES('mode','live')")
    before = path.read_bytes()
    resolver = tmp_path / 'backend' / 'name_resolver.py'
    resolver.write_text(resolver.read_text(encoding='utf-8') +
                        "\ndef name_cache_crypto(_key):\n    raise ValueError('SYNTHETIC_PRIVATE_ERROR')\n", encoding='utf-8')
    result = run_check(launcher, args=('--require-existing-db',))
    assert result.returncode != 0
    assert 'запуск отменён' in result.stderr
    assert 'SYNTHETIC_PRIVATE_ERROR' not in result.stderr + result.stdout
    assert path.read_bytes() == before


def test_launcher_rejects_old_demo_database_without_changing_it(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    (tmp_path / '.env').write_text(env_text(DATABASE_PATH='saved.sqlite3'), encoding='utf-8')
    path = tmp_path / 'saved.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        conn.execute("INSERT INTO app_metadata VALUES('mode','demo')")
    before = path.read_bytes()
    result = run_check(launcher, args=('--require-existing-db',))
    assert result.returncode != 0 and 'не live-база' in result.stderr
    assert path.read_bytes() == before


def test_launcher_refuses_a_port_already_served_by_an_old_process(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    (tmp_path / '.env').write_text(env_text(), encoding='utf-8')
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        port = listener.getsockname()[1]
        result = subprocess.run([sys.executable, str(launcher), '--port', str(port)], cwd=tmp_path,
                                env=dict(os.environ), capture_output=True, text=True, timeout=20)
        assert result.returncode != 0
        assert 'занят или недоступен' in result.stderr
        assert 'старый экземпляр' in result.stderr
        # The launcher did not stop the process that already owns the port.
        assert listener.getsockname()[1] == port
