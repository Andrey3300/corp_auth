"""Small, single-node SQLite store. Runtime database files are Git-ignored."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = '''
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS characters (
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    corporation_id INTEGER,
    corporation_name TEXT,
    -- SHA-256 of the EVE SSO character-owner hash; NULL legacy rows fail closed.
    owner_hash TEXT,
    is_primary INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS characters_user ON characters(user_id);
CREATE TABLE IF NOT EXISTS sessions (
    id_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL,
    mfa_at INTEGER
);
CREATE TABLE IF NOT EXISTS oauth_flows (
    state_hash TEXT PRIMARY KEY,
    verifier_encrypted TEXT NOT NULL,
    purpose TEXT NOT NULL,
    user_id TEXT,
    session_hash TEXT,
    requested_scopes TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS corporations (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    ticker TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS corporation_access (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    corporation_id INTEGER NOT NULL REFERENCES corporations(id) ON DELETE CASCADE,
    permission TEXT NOT NULL,
    PRIMARY KEY (user_id, corporation_id, permission)
);
-- Roles describe site permissions only; they do not grant EVE/ESI roles.
CREATE TABLE IF NOT EXISTS roles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS role_permissions (
    role_id TEXT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    permission TEXT NOT NULL,
    PRIMARY KEY (role_id, permission)
);
CREATE TABLE IF NOT EXISTS role_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role_id TEXT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    -- NULL means the entire single corporation group, including new corporations.
    corporation_id INTEGER REFERENCES corporations(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS role_assignment_group ON role_assignments(user_id,role_id) WHERE corporation_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS role_assignment_corp ON role_assignments(user_id,role_id,corporation_id) WHERE corporation_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS sources (
    character_id INTEGER PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
    corporation_id INTEGER NOT NULL REFERENCES corporations(id) ON DELETE CASCADE,
    refresh_token_encrypted TEXT NOT NULL,
    scopes TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'ready',
    last_error TEXT,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sources_corp ON sources(corporation_id);
CREATE TABLE IF NOT EXISTS sync_states (
    corporation_id INTEGER NOT NULL REFERENCES corporations(id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    status TEXT NOT NULL,
    last_success INTEGER,
    next_allowed_at INTEGER,
    last_error TEXT,
    source_character_id INTEGER,
    complete INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0,
    -- Number in the last accepted snapshot; NULL for pre-migration history.
    last_snapshot_count INTEGER,
    -- After a partial cached attempt, resume with a different source if possible.
    retry_source_after INTEGER,
    PRIMARY KEY (corporation_id, module)
);
CREATE TABLE IF NOT EXISTS records (
    corporation_id INTEGER NOT NULL REFERENCES corporations(id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    record_id TEXT NOT NULL,
    data TEXT NOT NULL,
    observed_at INTEGER NOT NULL,
    PRIMARY KEY (corporation_id, module, record_id)
);
CREATE INDEX IF NOT EXISTS records_module ON records(corporation_id, module);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    corporation_id INTEGER NOT NULL REFERENCES corporations(id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    kind TEXT NOT NULL,
    record_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    description TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    delivery_state TEXT NOT NULL DEFAULT 'not_configured',
    delivery_error TEXT,
    UNIQUE (corporation_id, module, kind, record_id, revision)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT,
    action TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS mfa_attempts (
    session_hash TEXT PRIMARY KEY,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until INTEGER NOT NULL DEFAULT 0,
    last_counter INTEGER NOT NULL DEFAULT -1
);
CREATE TABLE IF NOT EXISTS mfa_used_codes (
    counter INTEGER PRIMARY KEY,
    used_at INTEGER NOT NULL
);
'''


class Database:
    def __init__(self, path: str):
        self.path = path
        if path != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        conn.execute('PRAGMA busy_timeout = 10000')
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self):
        with self.connection() as conn:
            conn.executescript(SCHEMA)
            # Older test databases did not bind characters to EVE's owner hash.
            # Never populate legacy rows from an unverified subsequent login.
            if 'owner_hash' not in {row['name'] for row in conn.execute('PRAGMA table_info(characters)')}:
                conn.execute('ALTER TABLE characters ADD COLUMN owner_hash TEXT')
            sync_columns = {row['name'] for row in conn.execute('PRAGMA table_info(sync_states)')}
            if 'last_snapshot_count' not in sync_columns:
                # Do not infer the ESI count from previously retained archive rows.
                conn.execute('ALTER TABLE sync_states ADD COLUMN last_snapshot_count INTEGER')
            if 'retry_source_after' not in sync_columns:
                conn.execute('ALTER TABLE sync_states ADD COLUMN retry_source_after INTEGER')
            conn.execute('PRAGMA journal_mode = WAL')
            conn.execute('DELETE FROM sessions WHERE expires_at < ?', (int(time.time()),))
            conn.execute('DELETE FROM oauth_flows WHERE expires_at < ?', (int(time.time()),))
            # Initial role templates can be edited or replaced by the administrator.
            templates = [
                ('director', 'Director', ('members', 'contracts', 'structures', 'finance')),
                ('recruiter', 'HR / Recruiter', ('members',)),
                ('accountant', 'Accountant', ('finance',)),
                ('operations', 'FC / Operations', ('members', 'structures')),
                ('member', 'Member', ('members',)),
                ('guest', 'Guest', ()),
            ]
            # A metadata marker prevents deleted default roles from reappearing.
            conn.execute('CREATE TABLE IF NOT EXISTS app_metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            if not conn.execute("SELECT 1 FROM app_metadata WHERE key='roles_initialized'").fetchone():
                for role_id, name, permissions in templates:
                    conn.execute('INSERT OR IGNORE INTO roles(id,name,created_at) VALUES(?,?,?)', (role_id, name, int(time.time())))
                    conn.executemany('INSERT OR IGNORE INTO role_permissions(role_id,permission) VALUES(?,?)',
                                     [(role_id, permission) for permission in permissions])
                conn.execute("INSERT INTO app_metadata(key,value) VALUES('roles_initialized','1')")


def audit(conn: sqlite3.Connection, user_id: str | None, action: str, details: str = '') -> None:
    # Never pass tokens, authorization codes, secrets, or raw requests as details.
    conn.execute('INSERT INTO audit_log(user_id, action, details, created_at) VALUES(?,?,?,?)',
                 (user_id, action, details[:500], int(time.time())))


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
