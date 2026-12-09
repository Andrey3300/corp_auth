"""Optional integration checks for the Windows public reverse proxy template.

Set CADDY_BIN to a Caddy 2.11+ executable to run these tests. They use a local,
throwaway CA, synthetic OAuth values and a mock backend; no real EVE traffic.
"""
from __future__ import annotations

import base64
import http.client
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / 'deploy' / 'windows' / 'Caddyfile.example'
CADDY = os.environ.get('CADDY_BIN') or shutil.which('caddy')
pytestmark = pytest.mark.skipif(not CADDY, reason='Set CADDY_BIN to a Caddy 2.11+ binary')


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def request(port, path='/', *, secure=True, headers=None, method='GET', body=None):
    if secure:
        # Only for the throwaway local Caddy CA used by this test.
        context = ssl._create_unverified_context()
        conn = http.client.HTTPSConnection('localhost', port, context=context, timeout=5)
    else:
        conn = http.client.HTTPConnection('localhost', port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        return response.status, response.getheaders(), data
    finally:
        conn.close()


def test_unconfigured_template_rejects_placeholder():
    result = subprocess.run(
        [CADDY, 'validate', '--config', str(TEMPLATE), '--adapter', 'caddyfile'],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode != 0


def test_proxy_auth_redirect_limits_and_redacts_http_error_logs(tmp_path):
    password = 'test-only-password-4c21'
    credentials = base64.b64encode(f'tester:{password}'.encode()).decode()
    hashed = subprocess.run(
        [CADDY, 'hash-password', '--bcrypt-cost', '4'], input=password + '\n',
        capture_output=True, text=True, check=True, timeout=20,
    ).stdout.strip()

    seen = []
    post_sizes = []
    post_finished = threading.Event()

    class Backend(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            self.send_response(200)
            self.send_header('Content-Security-Policy', "default-src 'self'")
            self.end_headers()
            self.wfile.write(b'mock backend')

        def do_POST(self):
            # Caddy's request_body limit is streaming: the backend may see the
            # headers and a prefix, but not the complete oversized body. Wait
            # until the proxy finishes/aborts reading before responding; the
            # default 501 handler responds early and races the intended 413.
            self.connection.settimeout(2)
            size = 0
            remaining = int(self.headers.get('Content-Length', '0'))
            try:
                while remaining:
                    chunk = self.rfile.read(min(8192, remaining))
                    if not chunk:
                        break
                    size += len(chunk)
                    remaining -= len(chunk)
            except OSError:
                pass
            finally:
                post_sizes.append(size)
                post_finished.set()
            if not remaining:
                self.send_response(200)
                self.end_headers()

        def log_message(self, *_args):
            pass

    backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
    backend_thread = threading.Thread(target=backend.serve_forever, daemon=True)
    backend_thread.start()
    # The site name makes Caddy use HTTPS. All CA material stays in tmp_path.
    http_port, https_port = free_port(), free_port()
    while https_port == http_port:
        https_port = free_port()
    config = TEMPLATE.read_text(encoding='utf-8')
    config = config.replace('{\n', f'{{\n\tlocal_certs\n\tskip_install_trust\n\thttp_port {http_port}\n\thttps_port {https_port}\n', 1)
    config = config.replace('korpus.example.invalid', f'localhost:{https_port}')
    config = config.replace('REPLACE_WITH_BCRYPT_HASH', hashed)
    config = config.replace('reverse_proxy 127.0.0.1:3000', f'reverse_proxy 127.0.0.1:{backend.server_port}')
    config_path = tmp_path / 'Caddyfile'
    config_path.write_text(config, encoding='utf-8')

    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / 'config'),
               XDG_DATA_HOME=str(tmp_path / 'data'), APPDATA=str(tmp_path / 'appdata'),
               LOCALAPPDATA=str(tmp_path / 'localappdata'))
    checked = subprocess.run([CADDY, 'validate', '--config', str(config_path)], env=env,
                             capture_output=True, text=True, timeout=20)
    assert checked.returncode == 0, checked.stderr
    log_path = tmp_path / 'caddy.log'
    backend_stopped = False
    process = None
    try:
        with log_path.open('w', encoding='utf-8') as log:
            process = subprocess.Popen([CADDY, 'run', '--config', str(config_path)], env=env,
                                       stdout=log, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 20
            while True:
                if process.poll() is not None:
                    log.flush()
                    pytest.fail('Caddy exited during startup: ' + log_path.read_text(encoding='utf-8'))
                try:
                    status, _, _ = request(https_port)
                    if status == 401:
                        break
                except (OSError, ssl.SSLError, http.client.HTTPException):
                    pass
                if time.monotonic() >= deadline:
                    pytest.fail('Local Caddy did not start within 20 seconds')
                time.sleep(0.1)

            assert seen == []  # A request without basic credentials never reaches the app.
            status, headers, _ = request(http_port, secure=False)
            assert status in (301, 302, 307, 308)
            assert dict(headers)['Location'].startswith('https://localhost')
            assert not any(k.lower() == 'www-authenticate' for k, _ in headers)

            status, _, _ = request(https_port, headers={'Authorization': 'Basic ' + base64.b64encode(b'tester:wrong').decode()})
            assert status == 401
            assert seen == []

            auth = {'Authorization': 'Basic ' + credentials}
            status, headers, _ = request(https_port, '/api/health', headers=auth)
            assert status == 200
            assert dict(headers)['X-Frame-Options'] == 'DENY'
            policies = [v for k, v in headers if k.lower() == 'content-security-policy']
            assert "default-src 'self'" in policies
            assert "frame-ancestors 'none'" in policies
            assert 'Authorization' not in seen[-1][1]

            markers = ['TEST_CODE_8b64', 'TEST_STATE_8b64', 'TEST_REFERER_8b64', 'TEST_COOKIE_8b64']
            callback = f'/api/auth/callback?code={markers[0]}&state={markers[1]}'
            callback_headers = dict(auth, Referer='https://other.invalid/?code=' + markers[2],
                                    Cookie='flow=' + markers[3])
            status, _, _ = request(https_port, callback, headers=callback_headers)
            assert status == 200
            assert seen[-1][0] == callback  # The real backend must receive code and state.
            assert seen[-1][1]['Cookie'] == 'flow=' + markers[3]
            assert 'Authorization' not in seen[-1][1] and 'Referer' not in seen[-1][1]

            status, _, _ = request(https_port, '/api/auth/start', method='POST', headers=auth,
                                   body=b'x' * 300_000)
            assert status == 413
            # Some Caddy versions may reject from Content-Length before
            # contacting the backend; otherwise at most the bounded prefix is
            # streamed. Never claim that a streaming limit prevents all access.
            if post_finished.wait(3):
                assert len(post_sizes) == 1 and 0 <= post_sizes[0] <= 256 * 1024

            backend.shutdown()
            backend.server_close()
            backend_thread.join(timeout=5)
            backend_stopped = True
            status, _, _ = request(https_port, callback, headers=callback_headers)
            assert status == 502  # Exercise Caddy's upstream-error logging path.
    finally:
        if not backend_stopped:
            backend.shutdown()
            backend.server_close()
            backend_thread.join(timeout=5)
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)

    logs = log_path.read_text(encoding='utf-8')
    assert 'serving initial configuration' in logs  # The diagnostic logger is active.
    for secret in markers + [password, credentials]:
        assert secret not in logs
    assert 'http.log.error' not in logs
