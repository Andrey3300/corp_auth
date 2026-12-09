"""Start one loopback-only live instance using the local .env file.

The HTTPS proxy is started separately. This launcher ignores inherited settings
so another PowerShell session cannot change the database or disable the worker.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[2]
APP_ENV_KEYS = (
    'APP_MODE', 'DATABASE_PATH', 'APP_SESSION_SECRET', 'EVE_TOKEN_KEY',
    'EVE_CLIENT_ID', 'PUBLIC_BASE_URL', 'EVE_REDIRECT_URI',
    'SUPERADMIN_CHARACTER_ID', 'SUPERADMIN_TOTP_SECRET', 'ESI_USER_AGENT',
    'DISCORD_BOT_TOKEN', 'DISCORD_CHANNEL_ID', 'DISABLE_WORKER', 'ALLOW_INSECURE_LOCAL',
    'PILOT_DATA_ENABLED', 'CORPORATE_EXTENDED_ENABLED',
)


def port_number(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('порт должен быть числом от 1 до 65535') from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError('порт должен быть числом от 1 до 65535')
    return port


def main() -> int:
    parser = argparse.ArgumentParser(description='Start the HTTPS-backed Korpus live instance.')
    parser.add_argument('--check', action='store_true', help='Validate local settings without starting the server')
    parser.add_argument('--require-existing-db', action='store_true',
                        help='Refuse to start if the configured database file is missing')
    parser.add_argument('--port', type=port_number, default=3000,
                        help='Loopback port for the backend (default: 3000; use 8000 for an older Caddy config)')
    args = parser.parse_args()
    if not (ROOT / '.env').is_file():
        print('Нет файла .env. Настройте его по WINDOWS_PUBLIC.md.', file=sys.stderr)
        return 1

    # Resolve relative DATABASE_PATH values from the project root for both
    # --check and server startup, regardless of the caller's working directory.
    os.chdir(ROOT)
    # backend.config loads ROOT/.env on import, without overriding environment.
    # Clear every setting used by it first; changes affect only this child process.
    for key in APP_ENV_KEYS:
        os.environ.pop(key, None)
    sys.path.insert(0, str(ROOT))
    try:
        from backend.build import frontend_build_error
        from backend.config import Settings
        from backend.constants import APP_BUILD, APP_REVISION
        from backend.db import check_existing_database
        from backend.name_resolver import name_cache_crypto
        settings = Settings.from_env()
        # Exercise the exact crypto setup used by the name resolver without
        # opening the database or sending the key to output/network.
        name_cache_crypto(settings.token_key)
        database_exists = check_existing_database(settings.database_path)
    except RuntimeError as exc:
        print(f'Не запущено: {exc}', file=sys.stderr)
        return 1
    except Exception:
        print('Не удалось проверить настройки и файлы приложения; запуск отменён.', file=sys.stderr)
        return 1

    if not settings.start_worker or os.getenv('ALLOW_INSECURE_LOCAL') == '1':
        print('Не запущено: уберите DISABLE_WORKER=1 и ALLOW_INSECURE_LOCAL=1 из .env.', file=sys.stderr)
        return 1

    parsed = urlparse(settings.public_base_url)
    host = (parsed.hostname or '').lower().rstrip('.')
    try:
        ipaddress.ip_address(host)
        is_ip = True
    except ValueError:
        is_ip = False
    try:
        valid_port = parsed.port in (None, 443)
    except ValueError:
        valid_port = False
    local_suffixes = ('.invalid', '.test', '.local', '.localhost', '.internal', '.home.arpa')
    if (parsed.scheme != 'https' or not host or '.' not in host or is_ip
            or host.endswith(local_suffixes) or not valid_port):
        print('Не запущено: PUBLIC_BASE_URL должен быть публичным HTTPS-доменом на порту 443.', file=sys.stderr)
        return 1

    build_error = frontend_build_error(ROOT / 'frontend' / 'dist')
    if build_error:
        print(f'Не запущено: {build_error}', file=sys.stderr)
        return 1
    if not database_exists:
        if args.require_existing_db:
            print('Не запущено: указанная live-база не найдена. Проверьте сохранённую базу и DATABASE_PATH в .env.', file=sys.stderr)
            return 1
        print('Внимание: live-база не найдена; при запуске будет создана новая пустая база.', file=sys.stderr)

    if args.check:
        print(f'Настройки live/HTTPS, модуль названий и интерфейс {APP_BUILD} ({APP_REVISION}) прошли проверку. База: {"найдена" if database_exists else "не найдена"}. Порт, туннель, DNS, сертификат, CCP SSO и ESI этой командой не проверяются.')
        return 0

    # Warn clearly if an old server is still listening. Uvicorn repeats the
    # actual bind and remains the authority if the port changes after this check.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(('127.0.0.1', args.port))
    except OSError:
        print(f'Не запущено: порт 127.0.0.1:{args.port} занят или недоступен. Остановите только старый экземпляр КОРПУСА и проверьте порт.', file=sys.stderr)
        return 1
    print(f'Запуск {APP_BUILD} ({APP_REVISION}) только на 127.0.0.1:{args.port}; для доступа нужен HTTPS-прокси.', flush=True)
    import uvicorn
    uvicorn.run('backend.main:app', host='127.0.0.1', port=args.port, workers=1, access_log=False)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
