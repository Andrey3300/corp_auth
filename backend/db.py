"""Small, single-node SQLite store. Runtime database files are Git-ignored."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .chronology import chronological_key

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
    expires_at INTEGER NOT NULL,
    issued_at_ms INTEGER,
    -- Old/in-flight authorizations retain the disclosure they started with.
    sharing_policy TEXT NOT NULL DEFAULT 'corporation_v1'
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
-- Separate consent and encrypted personal snapshots; never reuse corporate records.
-- The encrypted token is mirrored with sources under source_lock when both exist.
CREATE TABLE IF NOT EXISTS pilot_authorizations (
    character_id INTEGER PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
    refresh_token_encrypted TEXT NOT NULL,
    scopes TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'ready',
    consent_corporation_id INTEGER,
    verified_corporation_id INTEGER,
    corporation_checked_at INTEGER,
    updated_at INTEGER NOT NULL,
    -- Legacy grants remain bound to the disclosure in effect at consent.
    sharing_policy TEXT NOT NULL DEFAULT 'corporation_v1'
);
CREATE TABLE IF NOT EXISTS pilot_snapshots (
    character_id INTEGER NOT NULL REFERENCES pilot_authorizations(character_id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    status TEXT NOT NULL,
    data_encrypted TEXT,
    complete INTEGER NOT NULL DEFAULT 0,
    last_success INTEGER,
    last_attempt_at INTEGER,
    last_error TEXT,
    last_error_at INTEGER,
    next_allowed_at INTEGER NOT NULL DEFAULT 0,
    backfill_state TEXT,
    PRIMARY KEY (character_id, module)
);
-- History is append/update only, unlike inventories and balances. Content is
-- encrypted per record so the archive can grow and be paginated independently.
CREATE TABLE IF NOT EXISTS pilot_history (
    character_id INTEGER NOT NULL REFERENCES pilot_authorizations(character_id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    record_id TEXT NOT NULL,
    sort_key TEXT NOT NULL DEFAULT '',
    data_encrypted TEXT NOT NULL,
    observed_at INTEGER NOT NULL,
    PRIMARY KEY (character_id, module, record_id)
);
CREATE INDEX IF NOT EXISTS pilot_history_order ON pilot_history(character_id,module,sort_key DESC,record_id DESC);
-- Detail data, like mail, is encrypted and retained until personal deletion.
CREATE TABLE IF NOT EXISTS pilot_details (
    character_id INTEGER NOT NULL REFERENCES pilot_authorizations(character_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    module TEXT NOT NULL,
    record_id TEXT NOT NULL,
    data_encrypted TEXT,
    status TEXT NOT NULL DEFAULT 'waiting',
    last_success INTEGER,
    last_attempt_at INTEGER,
    last_error TEXT,
    next_allowed_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (character_id,kind,record_id)
);
CREATE INDEX IF NOT EXISTS pilot_details_due ON pilot_details(character_id,next_allowed_at,last_attempt_at);
-- Preserve earlier observed versions of mutable details. Contents stay
-- encrypted and cascade with the personal authorization and parent detail.
CREATE TABLE IF NOT EXISTS pilot_detail_versions (
    id INTEGER PRIMARY KEY,
    character_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    record_id TEXT NOT NULL,
    data_encrypted TEXT NOT NULL,
    last_success INTEGER,
    FOREIGN KEY (character_id,kind,record_id)
        REFERENCES pilot_details(character_id,kind,record_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS pilot_detail_versions_order
    ON pilot_detail_versions(character_id,kind,record_id,id DESC);
-- The lookup cache is shared reference data, not a mapping from characters to
-- their records. Hash IDs and encrypt names, because even public IDs gathered
-- from personal snapshots may otherwise reveal which names were looked up.
CREATE TABLE IF NOT EXISTS eve_public_names (
    id_hash TEXT PRIMARY KEY,
    data_encrypted TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS eve_public_names_expiry ON eve_public_names(expires_at);
-- Public ESI identity/history can also be viewed for an unlinked roster member,
-- so this cache deliberately has no characters FK. It does not grant personal
-- access and is removed when the site character is unlinked or a vanished
-- roster-only character is no longer present in any stored roster.
CREATE TABLE IF NOT EXISTS pilot_public_cache (
    character_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    data_encrypted TEXT,
    status TEXT NOT NULL DEFAULT 'waiting',
    last_success INTEGER,
    last_attempt_at INTEGER,
    next_allowed_at INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    PRIMARY KEY (character_id,kind)
);
-- A bounded one-time scan adds records archived by older builds to the detail
-- queue. New records are enqueued atomically when their parent is saved.
CREATE TABLE IF NOT EXISTS pilot_detail_backfills (
    character_id INTEGER NOT NULL REFERENCES pilot_authorizations(character_id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    catalog_version INTEGER NOT NULL,
    cursor TEXT NOT NULL DEFAULT '',
    finished INTEGER NOT NULL DEFAULT 0,
    last_turn INTEGER NOT NULL DEFAULT 0,
    next_allowed_at INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    PRIMARY KEY (character_id,module,catalog_version)
);
CREATE TABLE IF NOT EXISTS pilot_mail_bodies (
    character_id INTEGER NOT NULL REFERENCES pilot_authorizations(character_id) ON DELETE CASCADE,
    mail_id INTEGER NOT NULL,
    data_encrypted TEXT,
    last_success INTEGER,
    next_allowed_at INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    PRIMARY KEY (character_id, mail_id)
);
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
    -- These cannot be reconstructed for errors stored by older versions.
    last_attempt_at INTEGER,
    last_error_at INTEGER,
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
-- On-demand corporate contract contents. Parent IDs must still exist in the
-- retained corporate contract records; no arbitrary ESI enumeration.
CREATE TABLE IF NOT EXISTS corporate_contract_details (
    corporation_id INTEGER NOT NULL REFERENCES corporations(id) ON DELETE CASCADE,
    contract_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    data_encrypted TEXT,
    last_success INTEGER,
    last_attempt_at INTEGER,
    next_allowed_at INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    retry_source_after INTEGER,
    PRIMARY KEY (corporation_id,contract_id,kind)
);
-- Opt-in sensitive corporate extensions: encrypted snapshots and observed
-- history are separate from legacy corporate records and personal data.
CREATE TABLE IF NOT EXISTS corporate_extended_snapshots (
    corporation_id INTEGER NOT NULL REFERENCES corporations(id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    data_encrypted TEXT,
    complete INTEGER NOT NULL DEFAULT 0,
    last_success INTEGER,
    last_attempt_at INTEGER,
    next_allowed_at INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    source_character_id INTEGER,
    progress_encrypted TEXT,
    last_snapshot_count INTEGER,
    retry_source_after INTEGER,
    PRIMARY KEY (corporation_id,module)
);
CREATE TABLE IF NOT EXISTS corporate_extended_history (
    corporation_id INTEGER NOT NULL,
    module TEXT NOT NULL,
    record_id TEXT NOT NULL,
    sort_key TEXT NOT NULL DEFAULT '',
    data_encrypted TEXT NOT NULL,
    observed_at INTEGER NOT NULL,
    PRIMARY KEY (corporation_id,module,record_id),
    FOREIGN KEY (corporation_id,module) REFERENCES corporate_extended_snapshots(corporation_id,module) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS corporate_extended_history_order
    ON corporate_extended_history(corporation_id,module,sort_key DESC,record_id DESC);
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


def assert_live_database(conn: sqlite3.Connection) -> None:
    """Reject old fictional databases before any schema change or data read."""
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('app_metadata','users')"
    )}
    marker = conn.execute("SELECT value FROM app_metadata WHERE key='mode'").fetchone() if 'app_metadata' in tables else None
    # A previous build always marked its databases. Also protect unmarked legacy
    # test databases: live user IDs are generated UUIDs, never this old seed ID.
    old_seed = conn.execute("SELECT 1 FROM users WHERE id='demo-user'").fetchone() if 'users' in tables else None
    if (marker and marker[0] != 'live') or old_seed:
        raise RuntimeError('Выбрана не live-база или база прежнего демонстрационного режима. Укажите существующую live-базу в DATABASE_PATH; не удаляйте и не перезаписывайте файлы базы.')


def prepare_name_cache(conn: sqlite3.Connection) -> None:
    """Reset only the known disposable plaintext cache from an interim build.

    It is not an archive or a source of personal snapshots: names will be
    resolved again as authorized records are displayed. Unknown table layouts
    fail closed rather than dropping data from a different database version.
    """
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='eve_public_names'").fetchone()
    if not exists:
        return
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(eve_public_names)')}
    if columns == {'id_hash', 'data_encrypted', 'expires_at'}:
        return
    legacy = (
        {'id', 'name', 'category', 'expires_at'},
        {'id', 'name', 'expires_at'},
        {'entity_id', 'name', 'category', 'expires_at'},
    )
    if columns not in legacy:
        raise RuntimeError('Неизвестная схема кеша названий EVE. Остановите сервер и проверьте резервную копию базы перед обновлением.')
    for table in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        references = conn.execute('SELECT "table" FROM pragma_foreign_key_list(?)', (table['name'],)).fetchall()
        if any(row['table'] == 'eve_public_names' for row in references):
            raise RuntimeError('Кеш названий связан с другими таблицами. Остановите сервер и проверьте резервную копию базы перед обновлением.')
    # An explicit transaction prevents a crash between removal and creation
    # from leaving an incompatible intermediate table behind.
    conn.execute('BEGIN IMMEDIATE')
    conn.execute('DROP TABLE eve_public_names')
    conn.execute('CREATE TABLE eve_public_names (id_hash TEXT PRIMARY KEY, data_encrypted TEXT NOT NULL, expires_at INTEGER NOT NULL)')
    conn.execute('CREATE INDEX eve_public_names_expiry ON eve_public_names(expires_at)')
    conn.commit()


def check_existing_database(path: str) -> bool:
    """Inspect an existing database without creating or changing it."""
    if path == ':memory:':
        return False
    db_path = Path(path)
    if not db_path.exists():
        return False
    if not db_path.is_file():
        raise RuntimeError('DATABASE_PATH указывает не на файл базы данных.')
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
        try:
            assert_live_database(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise RuntimeError('Не удалось прочитать существующую базу. Проверьте DATABASE_PATH и права доступа.') from exc
    return True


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
        # Overwrite deleted cells in the live database where SQLite can do so.
        # WAL files and independent backups still require separate handling.
        conn.execute('PRAGMA secure_delete = ON')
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
            # Check before CREATE/ALTER, WAL changes, cleanup, or role seeding.
            assert_live_database(conn)
            prepare_name_cache(conn)
            conn.executescript(SCHEMA)
            # Older test databases did not bind characters to EVE's owner hash.
            # Never populate legacy rows from an unverified subsequent login.
            if 'owner_hash' not in {row['name'] for row in conn.execute('PRAGMA table_info(characters)')}:
                conn.execute('ALTER TABLE characters ADD COLUMN owner_hash TEXT')
            if 'issued_at_ms' not in {row['name'] for row in conn.execute('PRAGMA table_info(oauth_flows)')}:
                conn.execute('ALTER TABLE oauth_flows ADD COLUMN issued_at_ms INTEGER')
            # Neither previously granted permissions nor a flow already open at
            # upgrade has seen the new site-wide recruitment disclosure.
            for table in ('oauth_flows', 'pilot_authorizations'):
                if 'sharing_policy' not in {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN sharing_policy TEXT NOT NULL DEFAULT 'corporation_v1'")
            if 'verified_corporation_id' not in {row['name'] for row in conn.execute('PRAGMA table_info(pilot_authorizations)')}:
                conn.execute('ALTER TABLE pilot_authorizations ADD COLUMN verified_corporation_id INTEGER')
                # Older experimental snapshots used the longer-cached public
                # character profile. Require a fresh affiliation check instead.
                conn.execute('UPDATE pilot_authorizations SET corporation_checked_at=NULL')
            if 'backfill_state' not in {row['name'] for row in conn.execute('PRAGMA table_info(pilot_snapshots)')}:
                conn.execute('ALTER TABLE pilot_snapshots ADD COLUMN backfill_state TEXT')
            sync_columns = {row['name'] for row in conn.execute('PRAGMA table_info(sync_states)')}
            if 'last_snapshot_count' not in sync_columns:
                # Do not infer the ESI count from previously retained archive rows.
                conn.execute('ALTER TABLE sync_states ADD COLUMN last_snapshot_count INTEGER')
            if 'retry_source_after' not in sync_columns:
                conn.execute('ALTER TABLE sync_states ADD COLUMN retry_source_after INTEGER')
            # A previous deadline or source update is not the time of that error.
            # Leave older rows NULL until a new attempt/recorded error occurs.
            for column in ('last_attempt_at', 'last_error_at'):
                if column not in sync_columns:
                    conn.execute(f'ALTER TABLE sync_states ADD COLUMN {column} INTEGER')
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
            if not conn.execute("SELECT 1 FROM app_metadata WHERE key='history_chronology_v1'").fetchone():
                # Older releases stored RFC 3339 text verbatim, which orders
                # fractions and timezone offsets incorrectly. Normalize only
                # date-like sort metadata; encrypted contents and IDs stay put.
                # Both tables and the marker commit together, or all roll back.
                conn.create_function('chronological_key', 1, chronological_key, deterministic=True)
                for table in ('pilot_history', 'corporate_extended_history'):
                    conn.execute(f"UPDATE {table} SET sort_key=chronological_key(sort_key) "
                                 "WHERE substr(sort_key,5,1)='-' AND substr(sort_key,8,1)='-'")
                conn.execute("INSERT INTO app_metadata(key,value) VALUES('history_chronology_v1','1')")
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
