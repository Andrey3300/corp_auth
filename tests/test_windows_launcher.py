"""Safety checks for the loopback-only public-test launcher (no real secrets)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pyotp
from cryptography.fernet import Fernet


ROOT = Path(__file__).resolve().parent.parent


def copy_launcher_and_backend(tmp_path):
    shutil.copytree(ROOT / 'backend', tmp_path / 'backend', ignore=shutil.ignore_patterns('__pycache__'))
    target = tmp_path / 'deploy' / 'windows'
    target.mkdir(parents=True)
    shutil.copy2(ROOT / 'deploy' / 'windows' / 'run_live.py', target / 'run_live.py')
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


def test_launcher_requires_dotenv_and_does_not_publish_demo(tmp_path):
    launcher = copy_launcher_and_backend(tmp_path)
    assert run_check(launcher).returncode != 0
    (tmp_path / '.env').write_text(env_text(APP_MODE='demo'), encoding='utf-8')
    result = run_check(launcher, env={'APP_MODE': 'live'})
    assert result.returncode != 0
    assert 'APP_MODE=live' in result.stderr


def test_launcher_uses_dotenv_not_inherited_demo_or_worker_flags(tmp_path):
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
