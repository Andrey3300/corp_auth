from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend import pilot_details, pilot_sync, sso
from backend.pilot_catalog import PILOT_MODULES
from tests.conftest import csrf, switch_session
from tests.test_pilots import CORP, PILOT, assign, pilot_app  # shared fixture

UUID = '3868eaed-8278-4cb7-9709-7d7de9c20dc7'


def saved(app, name, data):
    pilot_sync._save_snapshot(app.state.db, app.state.settings, PILOT, PILOT_MODULES[name], data,
                              True, '', 0, None, int(time.time()))


def permit_next(app):
    with app.state.db.connection() as conn:
        conn.execute('DELETE FROM app_metadata WHERE key=?', (f'pilot_detail_next:{PILOT}',))


def test_details_use_existing_scopes_known_ids_and_encrypted_cache(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_activity')
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'auction'}, {'contract_id': 12, 'type': 'courier'}])
    saved(pilot_app, 'calendar', [{'event_id': 44, 'title': 'private meeting'}])
    saved(pilot_app, 'freelance', {'freelance_jobs': [{'id': UUID, 'name': 'job'}]})
    saved(pilot_app, 'killmails', [{'killmail_id': 42, 'killmail_hash': 'a' * 40}])
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda _s, _d, _id, scope: f'token:{scope}')
    def get(_settings, path, token, params=None):
        calls.append((path, token))
        if path.endswith('/items'):
            return [{'record_id': 7, 'type_id': 8, 'quantity': 2, 'private': 'cargo', 'huge_id': 2**60}], {}
        if path.endswith('/participation'):
            return {'contributed': 123}, {}
        if path.startswith('/killmails/'):
            return {'victim': {'character_id': PILOT}, 'solar_system_id': 987}, {}
        return {'text': 'private event'}, {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(owner, pilot_app, 'owner'); switch_session(reader, pilot_app, 'reader')
        endpoint = f'/api/pilots/{PILOT}/details/contract_items/11'
        assert reader.post(endpoint).status_code == 403
        response = reader.post(endpoint, headers=csrf(reader))
        assert response.status_code == 200 and response.json()['items'][0]['huge_id'] == str(2**60)
        assert calls == [(f'/characters/{PILOT}/contracts/11/items', 'token:esi-contracts.read_character_contracts.v1')]
        assert reader.post(endpoint, headers=csrf(reader)).json() == response.json()
        assert len(calls) == 1
        # IDs not actually observed, an inapplicable bid, path injection and
        # categories without a grant never cause an arbitrary ESI call.
        for suffix in ['contract_items/999', 'contract_bids/12', 'bogus/11', 'contract_items/..%2F11']:
            assert reader.post(f'/api/pilots/{PILOT}/details/{suffix}', headers=csrf(reader)).status_code in (404, 405)
        assert reader.post(f'/api/pilots/{PILOT}/details/access_list/11', headers=csrf(reader)).status_code == 404
        assert len(calls) == 1
        permit_next(pilot_app)
        result = reader.post(f'/api/pilots/{PILOT}/details/freelance_participation/{UUID}', headers=csrf(reader))
        assert result.status_code == 200 and result.json()['items']['contributed'] == 123
        permit_next(pilot_app)
        result = reader.post(f'/api/pilots/{PILOT}/details/killmail/42', headers=csrf(reader))
        assert result.status_code == 200 and calls[-1] == (f'/killmails/42/{"a" * 40}', None)
        with pilot_app.state.db.connection() as conn:
            row = conn.execute("SELECT * FROM pilot_details WHERE character_id=? AND kind='contract_items' AND record_id='11'", (PILOT,)).fetchone()
            assert row['status'] == 'ok' and 'cargo' not in row['data_encrypted']
            assert conn.execute("SELECT 1 FROM audit_log WHERE action='pilot.detail_viewed' AND user_id='reader'").fetchone()
        assert owner.delete(f'/api/me/characters/{PILOT}/personal', headers=csrf(owner)).status_code == 200
        with pilot_app.state.db.connection() as conn:
            assert not conn.execute('SELECT 1 FROM pilot_details WHERE character_id=?', (PILOT,)).fetchone()
        assert reader.post(endpoint, headers=csrf(reader)).status_code == 404


def test_background_enqueues_only_relevant_details_and_processes_one(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'auction'}, {'contract_id': 12, 'type': 'courier'}])
    saved(pilot_app, 'access_lists', {'access_lists': [{'id': 23}]})
    with pilot_app.state.db.connection() as conn:
        jobs = {(r['kind'], r['record_id']) for r in conn.execute('SELECT kind,record_id FROM pilot_details WHERE character_id=?', (PILOT,))}
    assert jobs == {('contract_items', '11'), ('contract_bids', '11'), ('contract_items', '12'), ('access_list', '23')}
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    def get(_settings, path, token):
        calls.append(path)
        return {'id': 23, 'membership': {'characters': []}}, {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with sso.source_lock(PILOT):
        pilot_details.sync_one(pilot_app.state.db, pilot_app.state.settings, PILOT)
    assert calls == [f'/characters/{PILOT}/access-lists/23']
    with pilot_app.state.db.connection() as conn:
        assert conn.execute("SELECT status FROM pilot_details WHERE character_id=? AND kind='access_list'", (PILOT,)).fetchone()[0] == 'ok'
        assert conn.execute("SELECT COUNT(*) FROM pilot_details WHERE character_id=? AND status='ok'", (PILOT,)).fetchone()[0] == 1


def test_403_hides_prior_detail_but_retains_encrypted_data(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ([{'record_id': 99, 'private': 'preserve'}], {}))
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with sso.source_lock(PILOT):
        assert pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11')['items'][0]['private'] == 'preserve'
    with db.connection() as conn:
        conn.execute("UPDATE pilot_details SET next_allowed_at=0 WHERE character_id=?", (PILOT,))
    permit_next(pilot_app)
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (_ for _ in ()).throw(sso.ExternalError('denied', status=403, http_status=403)))
    with sso.source_lock(PILOT):
        try:
            pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11', refresh_cached=True)
        except sso.ExternalError:
            pass
        hidden = pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11')
    assert hidden['items'] is None and hidden['status'] == 'forbidden'
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM pilot_details WHERE character_id=? AND kind='contract_items'", (PILOT,)).fetchone()
        assert pilot_sync.decrypt_json(settings, row['data_encrypted'])[0]['private'] == 'preserve'


def test_role_removed_during_upstream_detail_request_never_returns_data(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_activity')
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    def get(*_):
        entered.set()
        assert release.wait(5)
        return [{'record_id': 1, 'private': 'do not disclose'}], {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        headers = csrf(reader)
        future = pool.submit(reader.post, f'/api/pilots/{PILOT}/details/contract_items/11', headers=headers)
        assert entered.wait(5)
        with pilot_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test' AND corporation_id=?", (CORP,))
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 404 and 'do not disclose' not in response.text


def test_session_logout_during_upstream_mail_request_does_not_return_mail(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_mail')
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    def get(*_):
        entered.set()
        assert release.wait(5)
        return {'body': 'confidential'}, {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        headers = csrf(reader)
        future = pool.submit(reader.post, f'/api/pilots/{PILOT}/mail/55', headers=headers)
        assert entered.wait(5)
        assert reader.post('/api/auth/logout', headers=headers).status_code == 200
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 401 and 'confidential' not in response.text


def test_asset_lookups_are_read_only_post_for_known_items_only(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_assets')
    big_id = 2**53 + 101
    saved(pilot_app, 'assets', [{'item_id': big_id, 'is_singleton': True}, {'item_id': 3, 'is_singleton': False}])
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return [{'item_id': big_id, 'name': 'Ship name'}], {}
    monkeypatch.setattr(sso, 'request_json', request)
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        prefix = f'/api/pilots/{PILOT}/details/'
        assert reader.post(prefix + 'asset_name/4', headers=csrf(reader)).status_code == 404
        assert reader.post(prefix + 'asset_name/3', headers=csrf(reader)).status_code == 404
        result = reader.post(prefix + f'asset_name/{big_id}', headers=csrf(reader))
        assert result.status_code == 200 and result.json()['items'][0]['item_id'] == str(big_id)
        assert len(calls) == 1
        method, url, args = calls[0]
        assert method == 'POST' and url == f'{sso.ESI_BASE}/characters/{PILOT}/assets/names'
        assert args['json_body'] == [big_id] and args['headers']['Authorization'] == 'Bearer token'
        assert reader.post(prefix + f'asset_name/{big_id}', headers=csrf(reader)).status_code == 200
        assert len(calls) == 1
    with pilot_app.state.db.connection() as conn:
        # Asset lookups are on demand: do not enqueue one network request for
        # every stack or accidentally run those requests in the worker.
        assert conn.execute("SELECT COUNT(*) FROM pilot_details WHERE character_id=? AND kind LIKE 'asset_%'", (PILOT,)).fetchone()[0] == 1
        conn.execute("UPDATE pilot_details SET next_allowed_at=0 WHERE character_id=? AND kind='asset_name'", (PILOT,))
    permit_next(pilot_app)
    with sso.source_lock(PILOT):
        pilot_details.sync_one(pilot_app.state.db, pilot_app.state.settings, PILOT)
    assert len(calls) == 1


def test_asset_lookup_rejects_bad_methods_ids_and_mismatched_response(pilot_app, monkeypatch):
    settings = pilot_app.state.settings
    for lookup, ids in [('delete', [1]), ('names', []), ('names', [1, 1]), ('names', [True]), ('names', [2**63])]:
        try:
            sso.esi_asset_lookup(settings, PILOT, lookup, ids, 'token')
        except sso.ExternalError:
            pass
        else:
            raise AssertionError('unsafe lookup accepted')
    saved(pilot_app, 'assets', [{'item_id': 7, 'is_singleton': True}])
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_asset_lookup', lambda *_: ([{'item_id': 8, 'name': 'another item'}], {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        result = owner.post(f'/api/pilots/{PILOT}/details/asset_name/7', headers=csrf(owner))
        assert result.status_code == 503 and 'another item' not in result.text


def test_existing_archives_are_scanned_in_bounded_restartable_batches(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    saved(pilot_app, 'contracts', [
        {'contract_id': i, 'type': 'auction' if i % 2 else 'courier'} for i in range(11, 18)
    ])
    saved(pilot_app, 'calendar', [{'event_id': 41, 'title': 'meeting'}])
    saved(pilot_app, 'access_lists', {'access_lists': [{'id': 23}]})
    # Simulate an archive created before the detail queue existed.
    with db.connection() as conn:
        conn.execute('DELETE FROM pilot_details WHERE character_id=?', (PILOT,))
    monkeypatch.setattr(pilot_details, 'BACKFILL_ROWS_PER_CYCLE', 2)
    with sso.source_lock(PILOT):
        # There are several independent parent modules. They are visited fairly,
        # and no more than two history rows of any module are processed at once.
        for _ in range(20):
            before = 0
            with db.connection() as conn:
                before = conn.execute("SELECT COUNT(*) FROM pilot_details WHERE character_id=? AND module='contracts'", (PILOT,)).fetchone()[0]
            pilot_details.enqueue_existing(db, settings, PILOT)
            with db.connection() as conn:
                after = conn.execute("SELECT COUNT(*) FROM pilot_details WHERE character_id=? AND module='contracts'", (PILOT,)).fetchone()[0]
                assert after - before <= 4  # at most two records, with two kinds each
                remaining = conn.execute('SELECT COUNT(*) FROM pilot_detail_backfills WHERE character_id=? AND finished=0', (PILOT,)).fetchone()[0]
            if not remaining:
                break
        assert not remaining
        # A subsequent pass is a no-op, not a new network request or duplicate.
        pilot_details.enqueue_existing(db, settings, PILOT)
    with db.connection() as conn:
        jobs = {(r['kind'], r['record_id']) for r in conn.execute('SELECT kind,record_id FROM pilot_details WHERE character_id=?', (PILOT,))}
        assert {(kind, str(i)) for i in range(11, 18) for kind in ('contract_items',)} <= jobs
        assert {(kind, str(i)) for i in (11, 13, 15, 17) for kind in ('contract_bids',)} <= jobs
        assert ('contract_bids', '12') not in jobs
        assert {('access_list', '23'), ('calendar_event', '41'), ('calendar_attendees', '41')} <= jobs
        assert conn.execute('SELECT COUNT(*) FROM pilot_history WHERE character_id=? AND module=?', (PILOT, 'contracts')).fetchone()[0] == 7


def test_corrupt_archived_parent_rolls_back_checkpoint_without_starving_other_modules(pilot_app):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}, {'contract_id': 12, 'type': 'courier'}])
    saved(pilot_app, 'calendar', [{'event_id': 41, 'title': 'meeting'}])
    with db.connection() as conn:
        conn.execute('DELETE FROM pilot_details WHERE character_id=?', (PILOT,))
        conn.execute("UPDATE pilot_history SET data_encrypted='corrupt' WHERE character_id=? AND module='contracts' AND record_id='12'", (PILOT,))
        for module in ('contracts', 'calendar'):
            conn.execute('INSERT INTO pilot_detail_backfills(character_id,module,catalog_version) VALUES(?,?,?)',
                         (PILOT, module, pilot_details.BACKFILL_CATALOG_VERSION))
        # Force the corrupt batch first while leaving calendar eligible next.
        conn.execute("UPDATE pilot_detail_backfills SET last_turn=10 WHERE module='calendar'")
    with sso.source_lock(PILOT):
        pilot_details.enqueue_existing(db, settings, PILOT)
        # Other modules may be visited first, but eventually contracts fails.
        for _ in range(10):
            with db.connection() as conn:
                row = conn.execute("SELECT * FROM pilot_detail_backfills WHERE character_id=? AND module='contracts'", (PILOT,)).fetchone()
            if row['last_error']:
                break
            pilot_details.enqueue_existing(db, settings, PILOT)
        assert row['last_error'] and row['cursor'] == '' and not row['finished']
        assert row['next_allowed_at'] >= int(time.time()) + 3500
        with db.connection() as conn:
            assert not conn.execute("SELECT 1 FROM pilot_details WHERE character_id=? AND module='contracts'", (PILOT,)).fetchone()
            assert conn.execute("SELECT data_encrypted FROM pilot_history WHERE character_id=? AND module='contracts' AND record_id='12'", (PILOT,)).fetchone()[0] == 'corrupt'
        for _ in range(10):
            pilot_details.enqueue_existing(db, settings, PILOT)
            with db.connection() as conn:
                if conn.execute("SELECT 1 FROM pilot_details WHERE character_id=? AND kind='calendar_event' AND record_id='41'", (PILOT,)).fetchone():
                    break
        else:
            raise AssertionError('corrupt contracts starved another module')


def test_detail_versions_are_encrypted_paginated_authorized_and_deleted(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_activity')
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    current = [{'record_id': 1, 'private': 'first value', 'huge_id': 2**60}]
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (current, {}))
    endpoint = f'/api/pilots/{PILOT}/details/contract_items/11'
    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as reader, TestClient(pilot_app, base_url='https://example.test') as stranger:
        switch_session(owner, pilot_app, 'owner'); switch_session(reader, pilot_app, 'reader'); switch_session(stranger, pilot_app, 'stranger')
        def refresh():
            with db.connection() as conn:
                conn.execute("UPDATE pilot_details SET next_allowed_at=0 WHERE character_id=? AND kind='contract_items' AND record_id='11'", (PILOT,))
            permit_next(pilot_app)
            response = owner.post(endpoint, headers=csrf(owner))
            assert response.status_code == 200
            # A cached response returns immediately; simulate the independent
            # worker for any due refresh and then read its published result.
            if pilot_app.state.detail_refreshes.run_once():
                response = owner.post(endpoint, headers=csrf(owner))
                assert response.status_code == 200
            return response.json()
        assert refresh()['version_count'] == 0
        assert refresh()['version_count'] == 0  # unchanged results do not grow the archive
        current = [{'record_id': 1, 'private': 'second value'}]
        assert refresh()['version_count'] == 1
        current = [{'record_id': 1, 'private': 'third value'}]
        assert refresh()['version_count'] == 2
        page = reader.get(endpoint + '/versions?limit=1').json()
        assert page['total'] == 2 and page['next_offset'] == 1
        assert page['items'][0]['items'][0]['private'] == 'second value'
        page = reader.get(endpoint + '/versions?offset=1&limit=1').json()
        assert page['next_offset'] is None and page['items'][0]['items'][0]['private'] == 'first value'
        assert page['items'][0]['items'][0]['huge_id'] == str(2**60)
        assert stranger.get(endpoint + '/versions').status_code == 404
        assert reader.get(endpoint + '/versions?limit=21').status_code == 422
        with db.connection() as conn:
            rows = conn.execute('SELECT data_encrypted FROM pilot_detail_versions').fetchall()
            assert len(rows) == 2 and all('value' not in row[0] for row in rows)
            assert conn.execute("SELECT 1 FROM audit_log WHERE user_id='reader' AND action='pilot.detail_history_viewed'").fetchone()
            conn.execute("UPDATE pilot_details SET status='forbidden' WHERE character_id=? AND kind='contract_items'", (PILOT,))
        assert reader.get(endpoint + '/versions').status_code == 404
        with db.connection() as conn:
            conn.execute("UPDATE pilot_details SET status='ok' WHERE character_id=? AND kind='contract_items'", (PILOT,))
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test' AND corporation_id=?", (CORP,))
        assert reader.get(endpoint + '/versions').status_code == 404
        assert owner.delete(f'/api/me/characters/{PILOT}/personal', headers=csrf(owner)).status_code == 200
        with db.connection() as conn:
            assert not conn.execute('SELECT 1 FROM pilot_detail_versions WHERE character_id=?', (PILOT,)).fetchone()
            assert not conn.execute('SELECT 1 FROM pilot_detail_backfills WHERE character_id=?', (PILOT,)).fetchone()


def test_existing_details_keep_cache_after_404_and_skip_unavailable_job(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}, {'contract_id': 12, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    calls = []
    def get(_settings, path, token):
        calls.append(path)
        if '/11/' in path:
            raise sso.ExternalError('Старый контракт больше недоступен.', status=404, http_status=404)
        return [{'record_id': 1}], {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with sso.source_lock(PILOT):
        pilot_details.sync_one(db, settings, PILOT)
        assert calls == [f'/characters/{PILOT}/contracts/11/items']
        with db.connection() as conn:
            failed = conn.execute("SELECT * FROM pilot_details WHERE character_id=? AND kind='contract_items' AND record_id='11'", (PILOT,)).fetchone()
            pause = int(conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_detail_next:{PILOT}',)).fetchone()[0])
        assert failed['next_allowed_at'] >= int(time.time()) + 86390
        assert pause <= int(time.time()) + 60
        # A request for a different, available record is not held for a day.
        permit_next(pilot_app)
        pilot_details.sync_one(db, settings, PILOT)
    assert calls[-1] == f'/characters/{PILOT}/contracts/12/items'


def test_worker_skips_jobs_without_granted_scope(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    saved(pilot_app, 'access_lists', {'access_lists': [{'id': 23}]})
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute('UPDATE pilot_authorizations SET scopes=? WHERE character_id=?',
                     (json.dumps([PILOT_MODULES['contracts'].scope]), PILOT))
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda _s, path, _t: (calls.append(path) or [{'record_id': 1}], {}))
    with sso.source_lock(PILOT):
        pilot_details.sync_one(db, settings, PILOT)
    assert calls == [f'/characters/{PILOT}/contracts/11/items']


def test_detail_versions_recheck_role_after_decryption(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_activity')
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute("UPDATE pilot_details SET status='ok',data_encrypted=? WHERE character_id=? AND kind='contract_items' AND record_id='11'",
                     (pilot_sync.encrypt_json(settings, [{'private': 'current'}]), PILOT))
        conn.execute("INSERT INTO pilot_detail_versions(character_id,kind,record_id,data_encrypted,last_success) VALUES(?,?,?,?,?)",
                     (PILOT, 'contract_items', '11', pilot_sync.encrypt_json(settings, [{'private': 'old secret'}]), int(time.time())))
    entered, release = threading.Event(), threading.Event()
    original = pilot_details.versions
    def slow_versions(*args):
        result = original(*args)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(pilot_details, 'versions', slow_versions)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.get, f'/api/pilots/{PILOT}/details/contract_items/11/versions')
        assert entered.wait(5)
        with db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test' AND corporation_id=?", (CORP,))
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 404 and 'old secret' not in response.text


def test_singleton_lookup_requires_actual_boolean_and_uppercase_uuid_archives_work(pilot_app, monkeypatch):
    saved(pilot_app, 'assets', [{'item_id': 7, 'is_singleton': 1}])
    saved(pilot_app, 'campaigns', [{'id': UUID.upper(), 'last_modified': '2025-01-01T00:00:00Z'}])
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ({'participation': 'known'}, {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        prefix = f'/api/pilots/{PILOT}/details/'
        assert owner.post(prefix + 'asset_name/7', headers=csrf(owner)).status_code == 404
        response = owner.post(prefix + 'campaign_participation/' + UUID.upper(), headers=csrf(owner))
        assert response.status_code == 200 and response.json()['items']['participation'] == 'known'


def test_forbidden_detail_remains_hidden_after_transient_error_until_success(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ([{'private': 'previous secret'}], {}))
    with sso.source_lock(PILOT):
        pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11')
        def reset():
            with db.connection() as conn:
                conn.execute("UPDATE pilot_details SET next_allowed_at=0 WHERE character_id=?", (PILOT,))
                conn.execute('DELETE FROM app_metadata WHERE key IN (?,?)',
                             (f'pilot_detail_next:{PILOT}', f'pilot_error_pause:{PILOT}'))
        reset()
        monkeypatch.setattr(sso, 'esi_get', lambda *_: (_ for _ in ()).throw(sso.ExternalError('denied', status=403)))
        try:
            pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11', refresh_cached=True)
        except sso.ExternalError:
            pass
        else:
            raise AssertionError('403 should deny the request')
        reset()
        monkeypatch.setattr(sso, 'esi_get', lambda *_: (_ for _ in ()).throw(sso.ExternalError('offline')))
        try:
            pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11', refresh_cached=True)
        except sso.ExternalError:
            pass
        else:
            raise AssertionError('a temporary failure must not expose a previously forbidden cache')
        with db.connection() as conn:
            row = conn.execute("SELECT * FROM pilot_details WHERE character_id=? AND kind='contract_items'", (PILOT,)).fetchone()
            assert row['status'] == 'forbidden'
            assert pilot_sync.decrypt_json(settings, row['data_encrypted'])[0]['private'] == 'previous secret'
        reset()
        monkeypatch.setattr(sso, 'esi_get', lambda *_: ([{'private': 'fresh'}], {}))
        assert pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11', refresh_cached=True)['items'][0]['private'] == 'fresh'


def test_malformed_success_respects_detail_ttl_without_overwriting_cache(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ([{'private': 'old'}], {}))
    with sso.source_lock(PILOT):
        pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11')
        with db.connection() as conn:
            conn.execute("UPDATE pilot_details SET next_allowed_at=0 WHERE character_id=?", (PILOT,))
        permit_next(pilot_app)
        monkeypatch.setattr(sso, 'esi_get', lambda *_: ({'wrong': 'shape'}, {}))
        result = pilot_details.get_detail(db, settings, PILOT, 'contract_items', '11', refresh_cached=True)
        assert result['items'][0]['private'] == 'old' and result['status'] == 'error'
        with db.connection() as conn:
            row = conn.execute("SELECT * FROM pilot_details WHERE character_id=? AND kind='contract_items'", (PILOT,)).fetchone()
            assert row['next_allowed_at'] >= int(time.time()) + 3590
            assert not conn.execute('SELECT 1 FROM pilot_detail_versions WHERE character_id=?', (PILOT,)).fetchone()


def test_large_new_detail_backlog_does_not_starve_refresh(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': i, 'type': 'courier'} for i in range(11, 30)])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    calls = []
    monkeypatch.setattr(sso, 'esi_get', lambda _s, path, _t: (calls.append(path) or [{'version': len(calls)}], {}))
    with db.connection() as conn:
        # The first record already has an older value and is due for refresh.
        conn.execute("UPDATE pilot_details SET status='ok',data_encrypted=?,last_attempt_at=?,next_allowed_at=0 WHERE character_id=? AND kind='contract_items' AND record_id='11'",
                     (pilot_sync.encrypt_json(settings, [{'version': 0}]), int(time.time()) - 3600, PILOT))
    with sso.source_lock(PILOT):
        for _ in range(4):
            permit_next(pilot_app)
            pilot_details.sync_one(db, settings, PILOT)
    assert len(calls) == 4
    assert calls[-1] == f'/characters/{PILOT}/contracts/11/items'
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM pilot_detail_versions WHERE character_id=? AND record_id='11'", (PILOT,)).fetchone()[0] == 1


def test_structure_lookup_uses_only_known_asset_location_and_extra_scope(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_assets')
    structure_id = 2**53 + 123
    saved(pilot_app, 'assets', [
        {'item_id': 7, 'location_id': structure_id, 'location_type': 'other', 'is_singleton': True},
        {'item_id': 8, 'location_id': 123, 'location_type': 'item', 'is_singleton': True},
        {'item_id': 9, 'location_id': 456, 'location_type': 'station', 'is_singleton': True},
    ])
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda _s, _d, _id, scope: f'token:{scope}')
    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return {'name': 'Accessible station', 'owner_id': 2**60, 'solar_system_id': 30000142}, {}
    monkeypatch.setattr(sso, 'request_json', request)
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        base = f'/api/pilots/{PILOT}/details/asset_structure/'
        for bad in ('7', '8', '123', '456', str(structure_id + 1), '../bad'):
            assert reader.post(base + bad, headers=csrf(reader)).status_code in (404, 405)
        assert not calls
        response = reader.post(base + str(structure_id), headers=csrf(reader))
        assert response.status_code == 200 and response.json()['items']['owner_id'] == str(2**60)
        assert len(calls) == 1
        method, url, args = calls[0]
        assert method == 'GET' and url == f'{sso.ESI_BASE}/universe/structures/{structure_id}'
        assert args['headers']['Authorization'] == 'Bearer token:esi-universe.read_structures.v1'
        assert reader.post(base + str(structure_id), headers=csrf(reader)).status_code == 200
        assert len(calls) == 1
        # A previously observed location does not authorize searching arbitrary
        # structures, and a changed asset cannot reuse a stale old location.
        saved(pilot_app, 'assets', [{'item_id': 7, 'location_id': structure_id + 1, 'location_type': 'other', 'is_singleton': True}])
        assert reader.post(base + str(structure_id), headers=csrf(reader)).status_code == 404
        with pilot_app.state.db.connection() as conn:
            # Keep the parent scope but remove the dedicated structure scope.
            conn.execute('UPDATE pilot_authorizations SET scopes=? WHERE character_id=?',
                         (json.dumps([PILOT_MODULES['assets'].scope]), PILOT))
        profile = reader.get(f'/api/pilots/{PILOT}').json()
        asset_module = next(m for c in profile['categories'] for m in c['modules'] if m['key'] == 'assets')
        assert next(d for d in asset_module['details'] if d['key'] == 'asset_structure')['available'] is False
        assert reader.post(base + str(structure_id + 1), headers=csrf(reader)).status_code == 403
        assert len(calls) == 1
    with pilot_app.state.db.connection() as conn:
        assert not conn.execute("SELECT 1 FROM pilot_details WHERE character_id=? AND kind='asset_structure' AND record_id=?", (PILOT, str(structure_id + 1))).fetchone()


def test_catalog_documentation_scope_list_matches_oauth():
    from pathlib import Path
    from backend.constants import MODULE_SCOPES
    from backend.pilot_catalog import PILOT_DETAILS, PILOT_SCOPES
    text = (Path(__file__).resolve().parents[1] / 'PILOT_ESI_CATALOG.md').read_text(encoding='utf-8')
    listed = text.split('### Scopes для разрешения в EVE Developers', 1)[1].split('```text', 1)[1].split('```', 1)[0]
    assert set(listed.split()) == set(PILOT_SCOPES) | set(MODULE_SCOPES.values())
    assert len(PILOT_MODULES) == 45 and len(PILOT_DETAILS) == 17
    assert len(PILOT_SCOPES) == 36
    assert 'esi-search.search_structures.v1' not in PILOT_SCOPES
    assert 'esi-planets.manage_planets.v1' not in PILOT_SCOPES
    assert PILOT_DETAILS['killmail'].ttl >= 30 * 86400


def test_cached_detail_does_not_wait_for_busy_collector_and_refreshes_separately(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute("UPDATE pilot_details SET status='ok',last_success=?,next_allowed_at=0,data_encrypted=? WHERE character_id=? AND kind='contract_items' AND record_id='11'",
                     (int(time.time()), pilot_sync.encrypt_json(settings, [{'record_id': 1, 'private': 'saved detail'}]), PILOT))
    entered, release = threading.Event(), threading.Event()
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (calls.append('network') or [{'record_id': 1, 'private': 'new detail'}], {}))
    def collector():
        with sso.source_lock(PILOT):
            entered.set()
            assert release.wait(5)
    with TestClient(pilot_app, base_url='https://example.test') as owner, ThreadPoolExecutor() as pool:
        switch_session(owner, pilot_app, 'owner')
        worker = pool.submit(collector)
        assert entered.wait(5)
        try:
            read = pool.submit(owner.post, f'/api/pilots/{PILOT}/details/contract_items/11', headers=csrf(owner))
            assert read.result(timeout=2).json()['items'][0]['private'] == 'saved detail'
            assert not calls
        finally:
            release.set()
            worker.result(timeout=5)
        assert pilot_app.state.detail_refreshes.run_once()
        assert calls == ['network']
        assert owner.post(f'/api/pilots/{PILOT}/details/contract_items/11', headers=csrf(owner)).json()['items'][0]['private'] == 'new detail'


def test_cached_mail_rechecks_role_after_decryption(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_mail')
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute('INSERT INTO pilot_mail_bodies(character_id,mail_id,data_encrypted,last_success) VALUES(?,?,?,?)',
                     (PILOT, 55, pilot_sync.encrypt_json(settings, {'body': 'private cached message'}), int(time.time())))
    entered, release = threading.Event(), threading.Event()
    original = pilot_sync.cached_mail_body
    def slow_read(*args):
        result = original(*args)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(pilot_sync, 'cached_mail_body', slow_read)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.post, f'/api/pilots/{PILOT}/mail/55', headers=csrf(reader))
        assert entered.wait(5)
        with db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test' AND corporation_id=?", (CORP,))
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 404 and 'private cached message' not in response.text


def test_cached_detail_rechecks_role_after_decryption(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_activity')
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute("UPDATE pilot_details SET status='ok',data_encrypted=? WHERE character_id=? AND kind='contract_items' AND record_id='11'",
                     (pilot_sync.encrypt_json(settings, [{'record_id': 1, 'private': 'cached detail secret'}]), PILOT))
    entered, release = threading.Event(), threading.Event()
    original = pilot_details.cached_detail
    def slow_read(*args):
        result = original(*args)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(pilot_details, 'cached_detail', slow_read)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.post, f'/api/pilots/{PILOT}/details/contract_items/11', headers=csrf(reader))
        assert entered.wait(5)
        with db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test' AND corporation_id=?", (CORP,))
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 404 and 'cached detail secret' not in response.text


def test_local_detail_revalidation_is_fast_and_enforces_forbidden_and_roles(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_activity')
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute("UPDATE pilot_details SET status='ok',data_encrypted=? WHERE character_id=? AND kind='contract_items' AND record_id='11'",
                     (pilot_sync.encrypt_json(settings, [{'private': 'local detail'}]), PILOT))
    entered, release = threading.Event(), threading.Event()
    def holder():
        with sso.source_lock(PILOT):
            entered.set()
            assert release.wait(5)
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (_ for _ in ()).throw(AssertionError('local GET contacted ESI')))
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        job = pool.submit(holder)
        assert entered.wait(5)
        try:
            endpoint = f'/api/pilots/{PILOT}/details/contract_items/11/cached'
            result = pool.submit(reader.get, endpoint).result(timeout=2)
            assert result.status_code == 200 and result.json()['items'][0]['private'] == 'local detail'
            assert reader.get(f'/api/pilots/{PILOT}/details/contract_items/999/cached').status_code == 404
            with db.connection() as conn:
                conn.execute("UPDATE pilot_details SET status='forbidden' WHERE character_id=? AND kind='contract_items'", (PILOT,))
            hidden = reader.get(endpoint).json()
            assert hidden['items'] is None and hidden['status'] == 'forbidden'
            with db.connection() as conn:
                conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test'")
            assert reader.get(endpoint).status_code == 404
        finally:
            release.set()
            job.result(timeout=5)


def test_deleting_personal_data_cancels_queued_detail_refresh(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute("UPDATE pilot_details SET status='ok',next_allowed_at=0,data_encrypted=? WHERE character_id=? AND kind='contract_items' AND record_id='11'",
                     (pilot_sync.encrypt_json(settings, [{'record_id': 1}]), PILOT))
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (_ for _ in ()).throw(AssertionError('deleted record was refreshed')))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        endpoint = f'/api/pilots/{PILOT}/details/contract_items/11'
        assert owner.post(endpoint, headers=csrf(owner)).json()['refresh_pending'] is True
        assert owner.delete(f'/api/me/characters/{PILOT}/personal', headers=csrf(owner)).status_code == 200
        assert not pilot_app.state.detail_refreshes.run_once()
        assert owner.get(endpoint + '/cached').status_code == 403


def test_known_forbidden_detail_is_local_even_when_collector_is_busy(pilot_app, monkeypatch):
    saved(pilot_app, 'contracts', [{'contract_id': 11, 'type': 'courier'}])
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute("UPDATE pilot_details SET status='forbidden',last_success=?,next_allowed_at=?,data_encrypted=? "
                     "WHERE character_id=? AND kind='contract_items' AND record_id='11'",
                     (int(time.time()), int(time.time()) + 3600,
                      pilot_sync.encrypt_json(settings, [{'private': 'forbidden detail secret'}]), PILOT))
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: pytest.fail('known forbidden detail must not call ESI'))
    def collector():
        with sso.source_lock(PILOT):
            entered.set()
            assert release.wait(5)
    with TestClient(pilot_app, base_url='https://example.test') as owner, ThreadPoolExecutor() as pool:
        switch_session(owner, pilot_app, 'owner')
        worker = pool.submit(collector)
        assert entered.wait(5)
        try:
            read = pool.submit(owner.post, f'/api/pilots/{PILOT}/details/contract_items/11', headers=csrf(owner))
            response = read.result(timeout=2)
            assert response.status_code == 200
            assert response.json()['status'] == 'forbidden'
            assert response.json()['items'] is None
            assert response.json()['version_count'] == 0
            assert response.json()['refresh_pending'] is False
            assert 'forbidden detail secret' not in response.text
        finally:
            release.set()
            worker.result(timeout=5)


def test_forbidden_or_unknown_mail_is_rejected_without_waiting_for_collector(pilot_app, monkeypatch):
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with db.connection() as conn:
        conn.execute('INSERT INTO pilot_mail_bodies(character_id,mail_id,data_encrypted,last_success) VALUES(?,?,?,?)',
                     (PILOT, 55, pilot_sync.encrypt_json(settings, {'body': 'forbidden mail secret'}), int(time.time())))
        conn.execute("UPDATE pilot_snapshots SET status='forbidden' WHERE character_id=? AND module='mail'", (PILOT,))
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: pytest.fail('known forbidden or unknown mail must not call ESI'))
    def collector():
        with sso.source_lock(PILOT):
            entered.set()
            assert release.wait(5)
    with TestClient(pilot_app, base_url='https://example.test') as owner, ThreadPoolExecutor() as pool:
        switch_session(owner, pilot_app, 'owner')
        headers = csrf(owner)
        worker = pool.submit(collector)
        assert entered.wait(5)
        try:
            response = pool.submit(owner.post, f'/api/pilots/{PILOT}/mail/55', headers=headers).result(timeout=2)
            assert response.status_code == 404 and 'forbidden mail secret' not in response.text
            with db.connection() as conn:
                conn.execute("UPDATE pilot_snapshots SET status='ok' WHERE character_id=? AND module='mail'", (PILOT,))
            response = pool.submit(owner.post, f'/api/pilots/{PILOT}/mail/999', headers=headers).result(timeout=2)
            assert response.status_code == 404
        finally:
            release.set()
            worker.result(timeout=5)
