from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import replace

from backend import sso
from backend.db import Database
from backend.name_resolver import MAX_QUEUE, NameResolver, discover_ids
from tests.conftest import make_settings


def setup_resolver(tmp_path):
    settings = replace(make_settings(tmp_path / 'names.sqlite3'), pilot_data_enabled=True)
    db = Database(settings.database_path)
    db.initialize()
    return db, settings, NameResolver(db, settings)


def test_discovery_is_bounded_and_does_not_query_private_or_arbitrary_ids():
    data = [
        {'type_id': 34, 'item_id': 99999999999, 'location_type': 'station', 'location_id': 60003760,
         'nested': {'skill_id': 3300, 'ship_type_id': 587}},
        {'location_type': 'item', 'location_id': 999999, 'mail_id': 55, 'secret_id': 1},
        {'recipient_type': 'mailing_list', 'recipient_id': 424242},
        {'recipient_type': 'character', 'recipient_id': 777},
        {'recipient_type': [], 'recipient_id': 888, 'location_type': {}, 'location_id': 999},
    ]
    assert set(discover_ids(data)) == {34, 60003760, 3300, 587, 777}
    assert not discover_ids({'type_id': True, 'skill_id': -1, 'ship_type_id': 2**63})
    assert len(discover_ids([{'type_id': i} for i in range(1, 6000)])) <= 2000


def test_equivalent_fernet_key_formats_preserve_name_cache(tmp_path):
    """Fernet 51 accepts both padded and unpadded keys, with ASCII whitespace."""
    db, settings, resolver = setup_resolver(tmp_path)
    padded = settings.token_key
    assert padded.endswith('=')
    # A row written by the previous padded-key implementation stays readable.
    legacy_hash = hmac.new(base64.urlsafe_b64decode(padded.encode()), b'korpus:public-name:v1:34', hashlib.sha256).hexdigest()
    assert resolver._id_hash(34) == legacy_hash
    payload = [{'type_id': 34}]
    with db.connection() as conn:
        conn.execute('INSERT INTO eve_public_names(id_hash,data_encrypted,expires_at) VALUES(?,?,?)',
                     (legacy_hash, resolver._encrypt('inventory_type', 'Saved name'), int(time.time()) + 3600))
    for formatted in (padded, padded.rstrip('='), ' \t' + padded + '\r\n',
                      padded[:7] + ' \t' + padded[7:].rstrip('=') + '\n'):
        other_settings = replace(settings, token_key=formatted)
        other_settings.validate()
        other = NameResolver(db, other_settings)
        assert other._id_hash(34) == resolver._id_hash(34)
        assert other.for_payload(payload) == ({'type_id:34': 'Saved name'}, False)


def test_cached_names_are_resolved_in_background_and_survive_restart(tmp_path, monkeypatch):
    db, settings, resolver = setup_resolver(tmp_path)
    payload = [{'type_id': 34, 'item_id': 999, 'quantity': 5}]
    calls = []
    def request(method, url, **kwargs):
        calls.append((method, url, kwargs['json_body'], kwargs['headers']['Accept-Language']))
        return ([{'id': 34, 'category': 'inventory_type', 'name': 'Тритан'}], {'Cache-Control': 'public, max-age=60'})
    monkeypatch.setattr(sso, 'request_json', request)
    assert resolver.for_payload(payload) == ({}, True)
    assert calls == []  # The page read never waits for ESI.
    assert resolver.run_once()
    assert calls == [('POST', sso.ESI_BASE + '/universe/names', [34], 'ru')]
    assert resolver.for_payload(payload) == ({'type_id:34': 'Тритан'}, False)
    # The lookup queue is in memory, but successfully resolved public names are
    # saved to the same database and available after a fresh app/resolver.
    assert NameResolver(db, settings).for_payload(payload) == ({'type_id:34': 'Тритан'}, False)


def test_unknown_or_temporary_errors_never_block_snapshot_and_are_throttled(tmp_path, monkeypatch):
    db, settings, resolver = setup_resolver(tmp_path)
    payload = [{'type_id': 123}]
    assert resolver.for_payload(payload) == ({}, True)
    monkeypatch.setattr(sso, 'request_json', lambda *_a, **_k: (_ for _ in ()).throw(sso.ExternalError('slow', status=429, retry_after=300)))
    assert not resolver.run_once()
    with db.connection() as conn:
        assert int(conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()[0]) >= int(time.time()) + 299
        assert not conn.execute('SELECT 1 FROM eve_public_names').fetchone()
    assert resolver.for_payload(payload) == ({}, True)


def test_invalid_or_unrequested_names_are_not_saved(tmp_path, monkeypatch):
    db, settings, resolver = setup_resolver(tmp_path)
    resolver.for_payload([{'type_id': 34}])
    monkeypatch.setattr(sso, 'request_json', lambda *_a, **_k: ([{'id': 35, 'category': 'inventory_type', 'name': 'wrong'}], {}))
    assert not resolver.run_once()
    with db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM eve_public_names').fetchone()


def test_queue_size_is_limited(tmp_path):
    _db, _settings, resolver = setup_resolver(tmp_path)
    for i in range(30):
        resolver.for_payload([{'type_id': i * 250 + n + 1} for n in range(250)])
    assert len(resolver._queue) <= MAX_QUEUE


def test_cache_encrypts_names_hashes_ids_and_respects_field_category(tmp_path, monkeypatch):
    db, _settings, resolver = setup_resolver(tmp_path)
    payload = [{'type_id': 34, 'system_id': 34, 'location_type': 'item', 'location_id': 34,
                'implants': [42], 'item_id': 999999}]
    assert resolver.for_payload(payload) == ({}, True)
    monkeypatch.setattr(sso, 'request_json', lambda *_a, **_k: ([
        {'id': 34, 'category': 'inventory_type', 'name': 'Секретное название'},
        {'id': 42, 'category': 'inventory_type', 'name': 'Имплант'},
    ], {}))
    assert resolver.run_once()
    names, pending = resolver.for_payload(payload)
    assert names == {'type_id:34': 'Секретное название', 'implant_type_id:42': 'Имплант'}
    assert not pending
    with db.connection() as conn:
        rows = conn.execute('SELECT id_hash,data_encrypted FROM eve_public_names').fetchall()
        assert len(rows) == 2
        assert all(row['id_hash'] not in ('34', '42') and len(row['id_hash']) == 64 for row in rows)
        assert all('Секретное название' not in row['data_encrypted'] and 'Имплант' not in row['data_encrypted'] for row in rows)
        assert not conn.execute('SELECT 1 FROM eve_public_names WHERE id_hash=?', (resolver._id_hash(999999),)).fetchone()


def test_deleting_shared_reference_cache_discards_inflight_response(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    db, _settings, resolver = setup_resolver(tmp_path)
    assert resolver.for_payload([{'type_id': 34}]) == ({}, True)
    entered, release = threading.Event(), threading.Event()
    def slow_request(*_a, **_k):
        entered.set()
        assert release.wait(5)
        return ([{'id': 34, 'category': 'inventory_type', 'name': 'Old name'}], {})
    monkeypatch.setattr(sso, 'request_json', slow_request)
    with ThreadPoolExecutor() as pool:
        work = pool.submit(resolver.run_once)
        assert entered.wait(5)
        resolver.clear()
        release.set()
        assert not work.result(timeout=5)
    with db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM eve_public_names').fetchone()
    assert not resolver._queue


def test_unknown_name_honors_negative_cache_deadline(tmp_path, monkeypatch):
    db, _settings, resolver = setup_resolver(tmp_path)
    resolver.for_payload([{'type_id': 34}])
    until = int(time.time()) + 7200
    monkeypatch.setattr(sso, 'request_json', lambda *_a, **_k: (_ for _ in ()).throw(
        sso.ExternalError('not found', status=404, http_status=404, cache_until=until)))
    assert resolver.run_once()
    assert resolver.for_payload([{'type_id': 34}]) == ({}, False)
    with db.connection() as conn:
        assert conn.execute('SELECT expires_at FROM eve_public_names').fetchone()[0] >= until


def test_batch_404_does_not_mark_valid_neighbors_missing(tmp_path, monkeypatch):
    from backend import name_resolver

    db, _settings, resolver = setup_resolver(tmp_path)
    clock = [2_000_000_000]
    monkeypatch.setattr(name_resolver.time, 'time', lambda: clock[0])
    calls = []

    def request(_method, _url, **kwargs):
        ids = kwargs['json_body']
        calls.append(ids)
        if 3 in ids:
            raise sso.ExternalError('batch not found', status=404, http_status=404,
                                    cache_until=int(clock[0]) + 65)
        return ([{'id': identifier, 'category': 'inventory_type', 'name': f'Name {identifier}'}
                 for identifier in ids], {})

    monkeypatch.setattr(sso, 'request_json', request)
    payload = [{'type_id': n} for n in (1, 2, 3, 4)]
    assert resolver.for_payload(payload) == ({}, True)
    assert resolver.run_once()
    # Do not cache a whole batch as absent, and respect the 404 deadline.
    with db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM eve_public_names').fetchone()
    clock[0] += 64
    assert not resolver.run_once()
    clock[0] += 1
    assert resolver.run_once()  # valid left half
    names, pending = resolver.for_payload(payload)
    assert names == {'type_id:1': 'Name 1', 'type_id:2': 'Name 2'}
    assert pending
    clock[0] += 5
    assert resolver.run_once()  # right half still has the invalid ID
    clock[0] += 65
    assert resolver.run_once()  # singleton 3 is the only negative entry
    clock[0] += name_resolver.NOT_FOUND_DELAY
    assert resolver.run_once()  # valid singleton 4
    names, pending = resolver.for_payload(payload)
    assert names == {'type_id:1': 'Name 1', 'type_id:2': 'Name 2', 'type_id:4': 'Name 4'}
    assert not pending
    assert calls == [[1, 2, 3, 4], [1, 2], [3, 4], [3], [4]]
    with db.connection() as conn:
        missing = conn.execute('SELECT data_encrypted,expires_at FROM eve_public_names WHERE id_hash=?',
                               (resolver._id_hash(3),)).fetchone()
        assert resolver._decrypt(missing['data_encrypted']) == ('unknown', None)
        assert missing['expires_at'] >= clock[0] + name_resolver.MISSING_TTL - name_resolver.NOT_FOUND_DELAY


def test_clear_discards_split_batches_and_late_404(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    db, _settings, resolver = setup_resolver(tmp_path)
    resolver.for_payload([{'type_id': 1}, {'type_id': 2}])
    entered, release = threading.Event(), threading.Event()
    def slow_404(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)
        raise sso.ExternalError('not found', status=404, http_status=404)
    monkeypatch.setattr(sso, 'request_json', slow_404)
    with ThreadPoolExecutor() as pool:
        work = pool.submit(resolver.run_once)
        assert entered.wait(5)
        resolver.clear()
        release.set()
        assert not work.result(timeout=5)
    assert not resolver._queue
    assert not resolver._split_batches
    with db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM eve_public_names').fetchone()


def test_known_plaintext_name_cache_upgrades_without_touching_snapshots(tmp_path):
    from cryptography.fernet import Fernet

    db, settings, _resolver = setup_resolver(tmp_path)
    now = int(time.time())
    secret = Fernet(settings.token_key.encode()).encrypt(b'{"items":["synthetic private"]}').decode()
    with db.connection() as conn:
        conn.execute('DROP TABLE eve_public_names')
        conn.execute('CREATE TABLE eve_public_names (id INTEGER PRIMARY KEY, name TEXT, category TEXT, expires_at INTEGER)')
        conn.execute("INSERT INTO eve_public_names VALUES(34,'Synthetic name','inventory_type',?)", (now + 300,))
        conn.execute("INSERT INTO users(id,created_at) VALUES('u',?)", (now,))
        conn.execute("INSERT INTO characters(id,user_id,name,created_at) VALUES(7,'u','Test pilot',?)", (now,))
        conn.execute("INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(7,?,'[]','ready',?)", (secret, now))
        conn.execute("INSERT INTO pilot_snapshots(character_id,module,status,data_encrypted,complete,last_success) VALUES(7,'assets','ok',?,1,?)", (secret, now))
    db.initialize()
    db.initialize()  # Repeat startup is harmless.
    with db.connection() as conn:
        assert {row['name'] for row in conn.execute('PRAGMA table_info(eve_public_names)')} == {'id_hash', 'data_encrypted', 'expires_at'}
        assert not conn.execute('SELECT 1 FROM eve_public_names').fetchone()
        assert conn.execute('SELECT data_encrypted FROM pilot_snapshots WHERE character_id=7').fetchone()[0] == secret
        assert conn.execute('SELECT refresh_token_encrypted FROM pilot_authorizations WHERE character_id=7').fetchone()[0] == secret
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_unknown_name_cache_schema_is_never_dropped(tmp_path):
    import pytest

    db, _settings, _resolver = setup_resolver(tmp_path)
    with db.connection() as conn:
        conn.execute('DROP TABLE eve_public_names')
        conn.execute('CREATE TABLE eve_public_names (identifier INTEGER, important_value TEXT)')
        conn.execute("INSERT INTO eve_public_names VALUES(1,'leave intact')")
    with pytest.raises(RuntimeError, match='Неизвестная схема'):
        db.initialize()
    with db.connection() as conn:
        assert conn.execute('SELECT important_value FROM eve_public_names').fetchone()[0] == 'leave intact'


def test_name_cache_upgrade_does_not_cascade_into_other_tables(tmp_path):
    import pytest

    db, _settings, _resolver = setup_resolver(tmp_path)
    with db.connection() as conn:
        conn.execute('DROP TABLE eve_public_names')
        conn.execute('CREATE TABLE eve_public_names (id INTEGER PRIMARY KEY, name TEXT, category TEXT, expires_at INTEGER)')
        conn.execute('CREATE TABLE reference_table (name_id INTEGER REFERENCES eve_public_names(id) ON DELETE CASCADE)')
        conn.execute("INSERT INTO eve_public_names VALUES(34,'Synthetic name','inventory_type',0)")
        conn.execute('INSERT INTO reference_table VALUES(34)')
    with pytest.raises(RuntimeError, match='связан с другими таблицами'):
        db.initialize()
    with db.connection() as conn:
        assert conn.execute('SELECT name_id FROM reference_table').fetchone()[0] == 34
        assert conn.execute('SELECT name FROM eve_public_names').fetchone()[0] == 'Synthetic name'


def test_batch_error_pause_survives_restart_and_shared_cache_clear(tmp_path, monkeypatch):
    from backend import name_resolver

    db, settings, resolver = setup_resolver(tmp_path)
    clock = [2_000_000_000]
    monkeypatch.setattr(name_resolver.time, 'time', lambda: clock[0])
    calls = []
    def request(_method, _url, **kwargs):
        ids = kwargs['json_body']
        calls.append(ids)
        if len(ids) > 1:
            raise sso.ExternalError('not found', status=404, http_status=404,
                                    cache_until=int(clock[0]) + 600)
        return ([{'id': ids[0], 'category': 'inventory_type', 'name': 'Known'}], {})
    monkeypatch.setattr(sso, 'request_json', request)
    resolver.for_payload([{'type_id': 1}, {'type_id': 2}])
    assert resolver.run_once()
    resolver.clear()
    restarted = NameResolver(db, settings)
    restarted.for_payload([{'type_id': 3}])
    clock[0] += 599
    assert not restarted.run_once()
    assert calls == [[1, 2]]
    clock[0] += 1
    assert restarted.run_once()
    assert restarted.for_payload([{'type_id': 3}]) == ({'type_id:3': 'Known'}, False)


def test_malformed_success_honors_upstream_cache_deadline_across_restart(tmp_path, monkeypatch):
    from backend import name_resolver

    db, settings, resolver = setup_resolver(tmp_path)
    clock = [2_000_000_000]
    monkeypatch.setattr(name_resolver.time, 'time', lambda: clock[0])
    calls = []
    def request(*_args, **_kwargs):
        calls.append(1)
        return ([{'id': 99, 'category': 'inventory_type', 'name': 'not requested'}],
                {'Cache-Control': 'max-age=3600'})
    monkeypatch.setattr(sso, 'request_json', request)
    resolver.for_payload([{'type_id': 1}])
    assert not resolver.run_once()
    restarted = NameResolver(db, settings)
    restarted.for_payload([{'type_id': 1}])
    clock[0] += 3599
    assert not restarted.run_once()
    assert len(calls) == 1
    clock[0] += 1
    assert not restarted.run_once()
    assert len(calls) == 2


def test_conflicting_record_types_never_share_an_ambiguous_name(tmp_path, monkeypatch):
    _db, _settings, resolver = setup_resolver(tmp_path)
    payload = [
        {'recipient_type': 'character', 'recipient_id': 777},
        {'recipient_type': 'corporation', 'recipient_id': 777},
        {'location_type': 'station', 'location_id': 6001},
        {'location_type': 'solar_system', 'location_id': 6001},
    ]
    assert resolver.for_payload(payload) == ({}, True)
    monkeypatch.setattr(sso, 'request_json', lambda *_args, **_kwargs: ([
        {'id': 777, 'category': 'character', 'name': 'Pilot'},
        {'id': 6001, 'category': 'station', 'name': 'Station'},
    ], {}))
    assert resolver.run_once()
    assert resolver.for_payload(payload) == ({}, False)


def test_unhashable_esi_category_is_a_throttled_invalid_response(tmp_path, monkeypatch):
    db, _settings, resolver = setup_resolver(tmp_path)
    resolver.for_payload([{'type_id': 34}])
    monkeypatch.setattr(sso, 'request_json', lambda *_args, **_kwargs: (
        [{'id': 34, 'category': ['inventory_type'], 'name': 'Invalid'}], {'Cache-Control': 'max-age=1800'}))
    assert not resolver.run_once()
    with db.connection() as conn:
        assert not conn.execute('SELECT 1 FROM eve_public_names').fetchone()
        deadline = int(conn.execute("SELECT value FROM app_metadata WHERE key='eve_names_next_attempt'").fetchone()[0])
        assert deadline >= int(time.time()) + 1799


def test_skinr_component_and_standing_ids_are_not_sent_as_inventory_types_or_private_data():
    payload = {'licenses': [{'component_id': 140, 'type': 'nanocoating', 'runs': {'unlimited': True}}],
               'standings': [{'from_id': 3009841, 'from_type': 'agent', 'standing': 0.1},
                             {'from_id': 500002, 'from_type': 'faction', 'standing': -1.2}]}
    assert discover_ids(payload) == []
