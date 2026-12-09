"""Live configuration. The application fails closed without required settings."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from cryptography.fernet import Fernet
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / '.env')


@dataclass(frozen=True)
class Settings:
    database_path: str
    session_secret: str
    token_key: str
    client_id: str
    redirect_uri: str
    public_base_url: str
    admin_character_id: str
    admin_totp_secret: str
    discord_bot_token: str
    discord_channel_id: str
    user_agent: str
    start_worker: bool = True
    # Opt in only after registering the displayed scopes and securing the site.
    pilot_data_enabled: bool = False
    # Corporate extensions can expose sensitive corporation-wide data and
    # request extra SSO scopes. They remain disabled on existing installations.
    corporate_extended_enabled: bool = False

    @property
    def mode(self) -> str:
        # Retained in API responses for older clients; there is no mode selector.
        return 'live'

    @property
    def secure_cookie(self) -> bool:
        return urlparse(self.public_base_url).scheme == 'https'

    @property
    def sso_configured(self) -> bool:
        return bool(self.client_id and self.redirect_uri)

    @classmethod
    def from_env(cls) -> 'Settings':
        # APP_MODE from older installations is deliberately ignored. A valid
        # live configuration is always required, even if it was previously set.
        default_db = ROOT / 'data' / 'live.sqlite3'
        settings = cls(
            database_path=os.getenv('DATABASE_PATH', '').strip() or str(default_db),
            session_secret=os.getenv('APP_SESSION_SECRET', ''),
            token_key=os.getenv('EVE_TOKEN_KEY', ''),
            client_id=os.getenv('EVE_CLIENT_ID', '').strip(),
            redirect_uri=os.getenv('EVE_REDIRECT_URI', '').strip(),
            public_base_url=os.getenv('PUBLIC_BASE_URL', '').rstrip('/'),
            admin_character_id=os.getenv('SUPERADMIN_CHARACTER_ID', '').strip(),
            admin_totp_secret=os.getenv('SUPERADMIN_TOTP_SECRET', '').strip().replace(' ', ''),
            discord_bot_token=os.getenv('DISCORD_BOT_TOKEN', '').strip(),
            discord_channel_id=os.getenv('DISCORD_CHANNEL_ID', '').strip(),
            user_agent=os.getenv('ESI_USER_AGENT', 'Korpus-EVE/0.1 (contact: configure ESI_USER_AGENT)'),
            start_worker=os.getenv('DISABLE_WORKER', '0') != '1',
            pilot_data_enabled=os.getenv('PILOT_DATA_ENABLED', '0') == '1',
            corporate_extended_enabled=os.getenv('CORPORATE_EXTENDED_ENABLED', '0') == '1',
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if not self.database_path or self.database_path == ':memory:':
            raise RuntimeError('Для live нужна файловая база данных, а не временная база в памяти')
        try:
            Fernet(self.token_key.encode())
        except Exception as exc:
            raise RuntimeError('EVE_TOKEN_KEY должен быть действительным ключом Fernet') from exc
        if self.discord_channel_id and not self.discord_channel_id.isdigit():
            raise RuntimeError('DISCORD_CHANNEL_ID должен содержать только цифры')
        if len(self.session_secret) < 32:
            raise RuntimeError('В live-режиме APP_SESSION_SECRET должен быть длиной не менее 32 символов')
        if not self.user_agent or 'configure ESI_USER_AGENT' in self.user_agent:
            raise RuntimeError('В live-режиме задайте ESI_USER_AGENT с названием приложения и контактом')
        if (not self.client_id or not self.admin_character_id.isdigit()
                or not 0 < int(self.admin_character_id) < 2**63 or len(self.admin_totp_secret) < 32):
            raise RuntimeError('В live-режиме нужны EVE_CLIENT_ID, корректный SUPERADMIN_CHARACTER_ID и TOTP-секрет не короче 32 символов')
        if not self.public_base_url or self.redirect_uri != self.public_base_url + '/api/auth/callback':
            raise RuntimeError('EVE_REDIRECT_URI должен совпадать с PUBLIC_BASE_URL + /api/auth/callback')
        parsed = urlparse(self.public_base_url)
        local_exception = os.getenv('ALLOW_INSECURE_LOCAL', '') == '1' and parsed.hostname in ('localhost', '127.0.0.1')
        if parsed.scheme != 'https' and not (parsed.scheme == 'http' and local_exception):
            raise RuntimeError('Для live-режима нужен HTTPS; исключение — только явно разрешённый localhost')
        if not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise RuntimeError('PUBLIC_BASE_URL должен быть origin без пути и учётных данных')
        try:
            import pyotp
            pyotp.TOTP(self.admin_totp_secret).now()
        except Exception as exc:
            raise RuntimeError('SUPERADMIN_TOTP_SECRET должен быть действительным Base32-секретом') from exc
