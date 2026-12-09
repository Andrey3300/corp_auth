from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from backend import pilot_sync, sso
from backend.main import create_app
from backend.pilot_catalog import PILOT_MODULES
from tests.conftest import make_settings


@pytest.fixture
def archive(tmp_path):
    settings = replace(make_settings(tmp_path / 'history.sqlite3'), pilot_data_enabled=True)
    app = create_app(settings)
    now = int(time.time())
    with app.state.db.connection() as conn:
        conn.execute("INSERT INTO users VALUES('owner',?)", (now,))
        conn.execute("INSERT INTO characters(id,user_id,name,is_primary,created_at) VALUES(1,'owner','pilot',1,?)", (now,))
        conn.execute("INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(1,'encrypted','[]','ready',?)", (now,))
    return app


def save(app, module, result):
    data, complete, warning, deadline, progress = result
    pilot_sync._save_snapshot(app.state.db, app.state.settings, 1, module, data, complete, warning, deadline, progress, int(time.time()))


def read_records(app, module):
    with app.state.db.connection() as conn:
        rows = conn.execute('SELECT data_encrypted FROM pilot_history WHERE character_id=1 AND module=?', (module,)).fetchall()
    return [pilot_sync.decrypt_json(app.state.settings, row[0]) for row in rows]


def test_paged_history_resumes_and_retains_aged_out_entries(archive, monkeypatch):
    calls = []
    def esi(_settings, path, token, params):
        assert path.endswith('/wallet/journal') and token == 'token'
        page = params['page']; calls.append(page)
        return [{'id': page, 'date': f'2024-01-{page:02}T00:00:00Z'}], {'X-Pages': '8'}
    monkeypatch.setattr(sso, 'esi_get', esi)
    module = PILOT_MODULES['journal']
    first = pilot_sync.collect(archive.state.settings, 1, module, 'token')
    assert calls == [1, 2, 3, 4, 5]
    assert not first[1] and first[4] == {'page': 6}
    save(archive, module, first)
    second = pilot_sync.collect(archive.state.settings, 1, module, 'token', first[4])
    assert calls == [1, 2, 3, 4, 5, 1, 6, 7, 8]
    assert second[1] and second[4] is None
    save(archive, module, second)
    assert {r['id'] for r in read_records(archive, 'journal')} == set(range(1, 9))
    # A later rolling ESI window drops all but one entry; the local archive keeps them.
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ([{'id': 8, 'date': '2024-01-08T00:00:00Z'}], {'X-Pages': '1'}))
    save(archive, module, pilot_sync.collect(archive.state.settings, 1, module, 'token'))
    assert {r['id'] for r in read_records(archive, 'journal')} == set(range(1, 9))


def test_inclusive_from_id_continues_backfill_and_bridges_new_gap(archive, monkeypatch):
    # ESI orders by time, not necessarily by the numerical value of IDs.
    ids = [90, 3, 700, 14, 9, 222, 80, 11, 600, 8, 510, 15, 12, 400]
    calls = []
    def esi(_settings, path, token, params):
        cursor = (params or {}).get('from_id')
        calls.append(cursor)
        start = ids.index(cursor) if cursor is not None else 0
        part = ids[start:start + 3]  # the cursor row itself is included
        return [{'transaction_id': i, 'date': f'2024-01-{ids.index(i) + 1:02}T00:00:00Z'} for i in part], {}
    monkeypatch.setattr(sso, 'esi_get', esi)
    module = PILOT_MODULES['transactions']
    progress = None
    for _ in range(6):
        result = pilot_sync.collect(archive.state.settings, 1, module, 'token', progress)
        save(archive, module, result)
        progress = result[4]
        if result[1]:
            break
    assert result[1] and progress['done']
    assert {r['transaction_id'] for r in read_records(archive, 'transactions')} == set(ids)
    assert None in calls and calls.count(None) >= 2
    # Several new pages arrive between polls; bridge from the fresh head back to
    # the previously observed head instead of silently dropping middle records.
    ids[:0] = [1001, 1002, 1003, 1004, 1005]
    for _ in range(4):
        result = pilot_sync.collect(archive.state.settings, 1, module, 'token', progress)
        save(archive, module, result)
        progress = result[4]
        if result[1]:
            break
    assert result[1] and not progress['gaps']
    assert {r['transaction_id'] for r in read_records(archive, 'transactions')} == set(ids)


def test_mail_backfill_beyond_five_pages_and_gap(archive, monkeypatch):
    ids = list(range(600, 0, -1))
    def esi(_settings, path, token, params):
        cursor = (params or {}).get('last_mail_id')
        values = [i for i in ids if cursor is None or i < cursor][:50]
        return [{'mail_id': i, 'timestamp': '2024-01-01T00:00:00Z', 'subject': f'mail {i}'} for i in values], {}
    monkeypatch.setattr(sso, 'esi_get', esi)
    module = PILOT_MODULES['mail']
    result = pilot_sync.collect(archive.state.settings, 1, module, 'token')
    save(archive, module, result)
    assert not result[1] and len(read_records(archive, 'mail')) == 250
    progress = result[4]
    ids[:0] = list(range(730, 600, -1))
    for _ in range(6):
        result = pilot_sync.collect(archive.state.settings, 1, module, 'token', progress)
        save(archive, module, result)
        progress = result[4]
        if result[1]:
            break
    assert result[1] and not progress['gaps']
    assert {r['mail_id'] for r in read_records(archive, 'mail')} == set(ids)


def test_opaque_cursors_follow_before_and_after_without_decoding(archive, monkeypatch):
    origin = datetime(2024, 1, 1, tzinfo=timezone.utc)
    rows = [{'id': f'objective-{i}', 'last_modified': (origin + timedelta(minutes=i)).isoformat()} for i in range(1200)]
    seen = []
    def esi(_settings, path, token, params):
        assert path.endswith('/military-campaigns/objectives')
        seen.append(dict(params))
        if 'before' in params:
            end = int(params['before'].split(':')[1]); start = max(0, end - 100)
        elif 'after' in params:
            start = int(params['after'].split(':')[1]); end = min(len(rows), start + 100)
        else:
            start = max(0, len(rows) - 100); end = len(rows)
        return {'objectives': rows[start:end], 'cursor': {'before': f'opaque:{start}', 'after': f'opaque:{end}'}}, {}
    monkeypatch.setattr(sso, 'esi_get', esi)
    module = PILOT_MODULES['campaigns']
    progress = None
    for _ in range(8):
        result = pilot_sync.collect(archive.state.settings, 1, module, 'token', progress)
        save(archive, module, result)
        progress = result[4]
        if result[1]:
            break
    assert result[1] and len(read_records(archive, 'campaigns')) == len(rows)
    assert any('before' in p for p in seen) and any('after' in p for p in seen)
    rows.append({'id': 'objective-new', 'last_modified': '2025-01-01T00:00:00+00:00'})
    result = pilot_sync.collect(archive.state.settings, 1, module, 'token', progress)
    save(archive, module, result)
    assert 'objective-new' in {r['id'] for r in read_records(archive, 'campaigns')}


def test_page_failure_keeps_cache_deadline_and_industry_includes_completed(archive, monkeypatch):
    def failed(_settings, path, token, params):
        if params['page'] == 1:
            return [{'id': 1}], {'X-Pages': '2', 'Cache-Control': 'max-age=180'}
        raise sso.ExternalError('temporary failure')
    monkeypatch.setattr(sso, 'esi_get', failed)
    before = int(time.time())
    with pytest.raises(sso.ExternalError) as caught:
        pilot_sync.collect(archive.state.settings, 1, PILOT_MODULES['journal'], 'token')
    assert caught.value.cache_until >= before + PILOT_MODULES['journal'].ttl
    assert read_records(archive, 'journal') == []
    called = []
    def industry(_settings, path, token, params):
        called.append(params)
        return [{'job_id': 1}], {}
    monkeypatch.setattr(sso, 'esi_get', industry)
    result = pilot_sync.collect(archive.state.settings, 1, PILOT_MODULES['industry'], 'token')
    assert called == [{'include_completed': 'true'}]
    assert result[0] == [{'job_id': 1}]


def test_cursor_initially_empty_then_backfills_new_multiple_pages(archive, monkeypatch):
    rows = []
    calls = []
    def esi(_settings, _path, _token, params):
        calls.append(dict(params))
        if 'before' in params:
            end = int(params['before']); start = max(0, end - 100)
        elif 'after' in params:
            start = int(params['after']); end = min(len(rows), start + 100)
        else:
            start, end = max(0, len(rows) - 100), len(rows)
        return {'objectives': rows[start:end], 'cursor': {'before': str(start), 'after': str(end)}}, {}
    monkeypatch.setattr(sso, 'esi_get', esi)
    module = PILOT_MODULES['campaigns']
    first = pilot_sync.collect(archive.state.settings, 1, module, 'token')
    assert first[1] and first[0] == []
    rows.extend({'id': f'objective-{i}', 'last_modified': '2025-01-01T00:00:00Z'} for i in range(350))
    second = pilot_sync.collect(archive.state.settings, 1, module, 'token', first[4])
    save(archive, module, second)
    assert second[1]
    assert len(read_records(archive, 'campaigns')) == 350
    assert any('before' in call for call in calls)


def test_calendar_scans_future_events_from_event_and_accumulates(archive, monkeypatch):
    # from_event advances chronologically and excludes the cursor event.
    events = [{'event_id': i, 'event_date': f'2027-01-{(i - 1) // 24 + 1:02}T{i % 24:02}:00:00Z', 'title': str(i)} for i in range(1, 301)]
    calls = []
    def esi(_settings, path, token, params=None):
        assert path.endswith('/calendar')
        cursor = (params or {}).get('from_event')
        calls.append(cursor)
        start = next((index + 1 for index, event in enumerate(events) if event['event_id'] == cursor), 0)
        return events[start:start + 50], {}
    monkeypatch.setattr(sso, 'esi_get', esi)
    module = PILOT_MODULES['calendar']
    first = pilot_sync.collect(archive.state.settings, 1, module, 'token')
    save(archive, module, first)
    assert not first[1] and first[4] == {'from_event': 250}
    second = pilot_sync.collect(archive.state.settings, 1, module, 'token', first[4])
    save(archive, module, second)
    assert second[1] and len(read_records(archive, 'calendar')) == 300
    # Calendar is a forward view: old events disappear upstream but stay in our archive.
    del events[:100]
    third = pilot_sync.collect(archive.state.settings, 1, module, 'token', second[4])
    save(archive, module, third)
    assert len(read_records(archive, 'calendar')) == 300
    assert calls[0] is None and 250 in calls


def test_pages_reject_inconsistent_modification_dates_and_overlapping_records(archive, monkeypatch):
    module = PILOT_MODULES['journal']
    def changed(_settings, _path, _token, params):
        page = params['page']
        return [{'id': page}], {'X-Pages': '2', 'Last-Modified': f'Sat, 01 Jan 2024 00:00:0{page} GMT'}
    monkeypatch.setattr(sso, 'esi_get', changed)
    with pytest.raises(sso.ExternalError, match='разным снимкам'):
        pilot_sync.collect(archive.state.settings, 1, module, 'token')
    def overlap(_settings, _path, _token, params):
        return [{'id': 1}], {'X-Pages': '2'}
    monkeypatch.setattr(sso, 'esi_get', overlap)
    with pytest.raises(sso.ExternalError, match='перекрываются'):
        pilot_sync.collect(archive.state.settings, 1, module, 'token')
    assert not read_records(archive, 'journal')


def test_large_inventory_has_explicit_bounded_partial_state(archive, monkeypatch):
    module = PILOT_MODULES['assets']
    calls = []
    def esi(_settings, _path, _token, params):
        calls.append(params['page'])
        return [{'item_id': params['page']}], {'X-Pages': str(pilot_sync.MAX_PAGES + 1)}
    monkeypatch.setattr(sso, 'esi_get', esi)
    data, complete, warning, _deadline, _progress = pilot_sync.collect(archive.state.settings, 1, module, 'token')
    assert len(data) == pilot_sync.MAX_PAGES and not complete
    assert 'не все страницы' in warning and calls[-1] == pilot_sync.MAX_PAGES


@pytest.mark.parametrize('key,id_key', [('mail', 'mail_id'), ('transactions', 'transaction_id')])
def test_empty_id_history_later_backfills_more_than_one_page(archive, monkeypatch, key, id_key):
    ids = []
    def esi(_settings, _path, _token, params):
        cursor = (params or {}).get('last_mail_id' if key == 'mail' else 'from_id')
        start = ids.index(cursor) + (1 if key == 'mail' else 0) if cursor is not None else 0
        batch = ids[start:start + (50 if key == 'mail' else 3)]
        return [{id_key: value} for value in batch], {}
    monkeypatch.setattr(sso, 'esi_get', esi)
    module = PILOT_MODULES[key]
    first = pilot_sync.collect(archive.state.settings, 1, module, 'token')
    assert first[1] and first[4]['high'] is None
    ids[:] = list(range(120, 0, -1)) if key == 'mail' else list(range(12, 0, -1))
    progress = first[4]
    for _ in range(8):
        result = pilot_sync.collect(archive.state.settings, 1, module, 'token', progress)
        save(archive, module, result)
        progress = result[4]
        if result[1]:
            break
    assert result[1] and {record[id_key] for record in read_records(archive, key)} == set(ids)


@pytest.mark.parametrize('key,field', [('campaigns', 'objectives'), ('paragon', 'listings')])
def test_cursor_deduplication_uses_page_direction_not_timestamp_strings(archive, monkeypatch, key, field):
    # Both routes order by modification time, but their cursor tokens, not a
    # lexicographic comparison of RFC3339 strings, establish page precedence.
    # Fractional seconds in a newer timestamp sort before the trailing 'Z' in
    # an older one, even though the timestamp is later in real time.
    ids = {name: f'00000000-0000-4000-8000-{number:012d}' for number, name in enumerate(
        ('same', 'forward_only', 'existing_before', 'both', 'older_only'), start=1)}
    def record(name, when, value):
        return {'id': ids[name], 'last_modified': when, 'value': value}

    module = PILOT_MODULES[key]
    save(archive, module, ([
        record('same', '2026-01-01T00:00:00Z', 'stored'),
        record('forward_only', '2026-01-01T00:00:00Z', 'stored'),
        record('existing_before', '2026-01-01T00:00:00.500Z', 'stored'),
    ], False, '', 0, None))
    progress = {'started': True, 'after': 'after-0', 'before': 'before-0', 'done': False}
    pages = {
        ('after', 'after-0'): ([
            record('same', '2026-01-01T00:00:00.100Z', 'forward-1'),
            record('forward_only', '2026-01-01T00:00:00.100Z', 'forward'),
            record('both', '2026-01-01T00:00:00.100Z', 'forward-1'),
        ], None, 'after-1'),
        ('after', 'after-1'): ([
            record('same', '2026-01-01T00:00:00.200Z', 'forward-2'),
            record('both', '2026-01-01T00:00:00.200Z', 'forward-2'),
        ], None, 'after-2'),
        ('after', 'after-2'): ([], None, None),
        ('before', 'before-0'): ([
            record('same', '2026-01-01T00:00:00Z', 'older'),
            record('both', '2026-01-01T00:00:00Z', 'older'),
            record('existing_before', '2026-01-01T00:00:00Z', 'older'),
            record('older_only', '2026-01-01T00:00:00.400Z', 'older-1'),
        ], 'before-1', None),
        ('before', 'before-1'): ([
            record('older_only', '2026-01-01T00:00:00Z', 'older-2'),
        ], 'before-2', None),
        ('before', 'before-2'): ([], None, None),
    }
    calls = []
    def esi(_settings, _path, _token, params):
        direction = 'after' if 'after' in params else 'before'
        page = (direction, params[direction])
        calls.append(page)
        records, before, after = pages[page]
        return {field: records, 'cursor': {'before': before, 'after': after}}, {}
    monkeypatch.setattr(sso, 'esi_get', esi)

    result = pilot_sync.collect(archive.state.settings, 1, module, 'token', progress)
    assert calls == [('after', 'after-0'), ('after', 'after-1'), ('after', 'after-2'),
                     ('before', 'before-0'), ('before', 'before-1')]
    assert not result[1]
    save(archive, module, result)
    values = {item['id']: item['value'] for item in read_records(archive, key)}
    assert values == {ids['same']: 'forward-2', ids['forward_only']: 'forward',
                      ids['existing_before']: 'stored', ids['both']: 'forward-2',
                      ids['older_only']: 'older-1'}

    # Resume from the committed checkpoint as after a process restart.
    with archive.state.db.connection() as conn:
        checkpoint = conn.execute('SELECT backfill_state FROM pilot_snapshots WHERE character_id=1 AND module=?',
                                  (key,)).fetchone()[0]
    progress = pilot_sync.decrypt_json(archive.state.settings, checkpoint)
    assert progress['after'] == 'after-2' and progress['before'] == 'before-2'
    finished = pilot_sync.collect(archive.state.settings, 1, module, 'token', progress)
    assert finished[1] and finished[4]['done']
    save(archive, module, finished)
    assert {item['id']: item['value'] for item in read_records(archive, key)} == values


@pytest.mark.parametrize('key,valid', [
    ('access_lists', {'access_lists': []}),
    ('skills', {'skills': [], 'total_sp': 0}),
    ('attributes', {'charisma': 0, 'intelligence': 0, 'memory': 0, 'perception': 0, 'willpower': 0}),
    ('clones', {'jump_clones': []}),
    ('freelance', {'freelance_jobs': []}),
    ('mercenary_operations', {'operations': []}),
    ('mercenary_dens', {'mercenary_dens': []}),
    ('skinr', {'licenses': []}),
    ('skinr_components', {'licenses': []}),
    ('online', {'online': False}),
    ('location', {'solar_system_id': 30000142}),
    ('ship', {'ship_type_id': 1, 'ship_item_id': 2, 'ship_name': ''}),
    ('fleet', {'fleet_id': 1, 'wing_id': -1, 'squad_id': -1, 'role': '', 'fleet_boss_id': 2}),
    ('fw_stats', {'kills': {}, 'victory_points': {}}),
])
def test_object_snapshots_reject_missing_or_wrong_required_top_level_fields(archive, monkeypatch, key, valid):
    module = PILOT_MODULES[key]
    response = valid
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (response, {'Cache-Control': 'max-age=180'}))
    good = pilot_sync.collect(archive.state.settings, 1, module, 'token')
    assert good[0] == valid
    save(archive, module, good)
    with archive.state.db.connection() as conn:
        original = conn.execute('SELECT data_encrypted FROM pilot_snapshots WHERE character_id=1 AND module=?',
                                (key,)).fetchone()[0]
    for field, expected in valid.items():
        wrong_type = True if type(expected) is int else (123 if type(expected) is str else 'wrong type')
        for bad in (None, wrong_type):
            response = dict(valid)
            if bad is None:
                del response[field]
            else:
                response[field] = bad
            now = int(time.time())
            with pytest.raises(sso.ExternalError) as caught:
                pilot_sync.collect(archive.state.settings, 1, module, 'token')
            assert caught.value.cache_until >= now + module.ttl
            with archive.state.db.connection() as conn:
                assert conn.execute('SELECT data_encrypted FROM pilot_snapshots WHERE character_id=1 AND module=?',
                                    (key,)).fetchone()[0] == original


@pytest.mark.parametrize('key', ['mail_labels', 'fatigue', 'roles'])
def test_object_snapshots_with_no_required_fields_allow_empty_objects(archive, monkeypatch, key):
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ({}, {}))
    result = pilot_sync.collect(archive.state.settings, 1, PILOT_MODULES[key], 'token')
    assert result[0] == {} and result[1]


@pytest.mark.parametrize('timestamp', ['2025-01-01T00:00:00Z', None])
def test_cursor_duplicates_do_not_require_distinct_timestamps(archive, timestamp):
    module = PILOT_MODULES['campaigns']
    identifier = '12345678-1234-4234-8234-123456789012'
    def item(value):
        result = {'id': identifier, 'value': value}
        if timestamp is not None:
            result['last_modified'] = timestamp
        return result
    save(archive, module, ([item('stored')], True, '', 0, None))
    rows = pilot_sync._CursorRecords()
    rows.add_forward([item('newer observation')])
    rows.add_before([item('older overlap')])
    save(archive, module, (rows, False, '', 0, {'after': 'a', 'before': 'b'}))
    assert read_records(archive, module.key)[0]['value'] == 'newer observation'


def test_pilot_history_and_checkpoint_rollback_together_on_write_failure(archive):
    module = PILOT_MODULES['journal']
    old = {'id': 1, 'date': '2025-01-01T00:00:00Z', 'amount': 1}
    save(archive, module, ([old], True, '', 0, None))
    with archive.state.db.connection() as conn:
        conn.execute("""CREATE TRIGGER reject_pilot_history BEFORE INSERT ON pilot_history
                        WHEN NEW.record_id='2' BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
    with pytest.raises(Exception):
        save(archive, module, ([{'id': 1, 'date': old['date'], 'amount': 9},
                                {'id': 2, 'date': '2025-01-02T00:00:00Z', 'amount': 2}],
                               False, 'partial', 0, {'page': 3}))
    assert read_records(archive, module.key) == [old]
    with archive.state.db.connection() as conn:
        row = conn.execute("SELECT complete,backfill_state FROM pilot_snapshots WHERE character_id=1 AND module='journal'").fetchone()
        assert row['complete'] and row['backfill_state'] is None


@pytest.mark.parametrize('key,payload', [
    ('online', {'online': True}),
    ('wallet', 123.0),
    ('orders', [{'order_id': 1}]),
    ('mail', []),
    ('transactions', []),
    ('calendar', []),
    ('campaigns', {'objectives': [], 'cursor': {}}),
])
def test_single_response_rejects_unexpected_page_count(archive, monkeypatch, key, payload):
    module = PILOT_MODULES[key]
    monkeypatch.setattr(sso, 'esi_get', lambda *_args, **_kwargs: (payload, {'X-Pages': '2'}))
    with pytest.raises(sso.ExternalError) as exc:
        pilot_sync.collect(archive.state.settings, 1, module, 'token')
    assert exc.value.cache_until >= int(time.time()) + module.ttl - 2


def test_later_cursor_response_with_unexpected_pages_discards_whole_batch(archive, monkeypatch):
    calls = []
    def esi(_settings, _path, _token, params):
        calls.append(params)
        if params is None:
            return [{'mail_id': i} for i in range(100, 50, -1)], {}
        return [], {'x-pages': '2'}
    monkeypatch.setattr(sso, 'esi_get', esi)
    module = PILOT_MODULES['mail']
    with pytest.raises(sso.ExternalError) as caught:
        pilot_sync.collect(archive.state.settings, 1, module, 'token')
    assert len(calls) == 2
    assert caught.value.cache_until >= int(time.time()) + module.ttl - 2
    assert read_records(archive, 'mail') == []
