from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import pilot_details, pilot_sync, pilots, sso
from backend.pilot_catalog import PILOT_MODULES
from tests.conftest import csrf, switch_session
from tests.test_pilots import CORP, PILOT, assign, pilot_app  # shared fixture


def save(app, module, data, *, complete=True):
    pilot_sync._save_snapshot(app.state.db, app.state.settings, PILOT, PILOT_MODULES[module],
                              data, complete, '', 0, None, int(time.time()))


def test_journal_filters_search_entire_encrypted_archive_before_pagination(pilot_app):
    base_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
    # All 61 player transfers are older than 130 more recent NPC bounty rows.
    rows = [{'id': 1000 + i, 'date': (base_time + timedelta(minutes=i)).isoformat(),
             'ref_type': 'player_donation' if i < 61 else 'bounty_prizes',
             'description': f'private entry {i}'} for i in range(191)]
    extra = [
        {'id': 4000 + i, 'date': f'2025-02-{i + 1:02}T00:00:00Z', 'ref_type': kind}
        for i, kind in enumerate(['bounty', 'bounty_prize', 'bounty_prize_corporation_tax',
                                  'bounty_reimbursement', 'bounty_surcharge', 'npc_bounty_security_tax',
                                  'corporation_payment', 'corporation_account_withdrawal',
                                  'corporation_account_deposit', 'unknown_future_ref'])
    ]
    save(pilot_app, 'journal', rows + extra, complete=False)
    with pilot_app.state.db.connection() as conn:
        before = [tuple(row) for row in conn.execute("SELECT record_id,data_encrypted FROM pilot_history WHERE character_id=? AND module='journal' ORDER BY record_id", (PILOT,))]
    assert all('player_donation' not in ciphertext and 'private entry' not in ciphertext for _, ciphertext in before)

    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as stranger:
        switch_session(owner, pilot_app, 'owner'); switch_session(stranger, pilot_app, 'stranger')
        url = f'/api/pilots/{PILOT}/data/journal'
        assert stranger.get(url + '?journal_filter=donations').status_code == 404
        first_all = owner.get(url + '?limit=50').json()
        assert all(item.get('ref_type') != 'player_donation' for item in first_all['items'])
        assert first_all['journal_filter'] == 'all' and not first_all['complete']
        seen = []
        for offset in range(0, 65, 13):
            page = owner.get(url, params={'journal_filter': 'donations', 'limit': 13, 'offset': offset}).json()
            assert page['journal_filter'] == 'donations' and page['total'] == 61 and not page['complete']
            seen.extend(item['id'] for item in page['items'])
        assert seen == list(range(1060, 999, -1))
        assert owner.get(url, params={'journal_filter': 'donations', 'offset': 999}).json()['items'] == []
        bounty = owner.get(url + '?journal_filter=bounty').json()
        assert bounty['total'] == 136
        assert all(item['ref_type'] in pilots.JOURNAL_BOUNTY_TYPES for item in bounty['items'])
        corp = owner.get(url + '?journal_filter=corporate_transfers').json()
        assert corp['total'] == 3 and {item['ref_type'] for item in corp['items']} == pilots.JOURNAL_CORPORATE_TRANSFERS
        other = owner.get(url + '?journal_filter=without_bounty&limit=200').json()
        assert other['total'] == 66  # transfers, unknown type, and the old record without ref_type
        assert all(item.get('ref_type') not in pilots.JOURNAL_BOUNTY_TYPES for item in other['items'])
        assert owner.get(url + '?journal_filter=invalid').status_code == 400
        assert owner.get(f'/api/pilots/{PILOT}/data/wallet?journal_filter=donations').status_code == 400
        assert owner.get(url + '?journal_filter=' + 'x' * 33).status_code == 422
    with pilot_app.state.db.connection() as conn:
        after = [tuple(row) for row in conn.execute("SELECT record_id,data_encrypted FROM pilot_history WHERE character_id=? AND module='journal' ORDER BY record_id", (PILOT,))]
    assert before == after  # filtering adds no plaintext/derived on-disk index


def test_filter_migrates_legacy_snapshot_and_cannot_silently_skip_corrupt_rows(pilot_app):
    legacy = [{'id': 777, 'date': '2023-01-01T00:00:00Z', 'ref_type': 'player_donation'}]
    with pilot_app.state.db.connection() as conn:
        conn.execute("UPDATE pilot_snapshots SET data_encrypted=? WHERE character_id=? AND module='journal'",
                     (pilot_sync.encrypt_json(pilot_app.state.settings, legacy), PILOT))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        url = f'/api/pilots/{PILOT}/data/journal?journal_filter=donations'
        result = owner.get(url)
        assert result.status_code == 200 and result.json()['items'] == legacy
        with pilot_app.state.db.connection() as conn:
            # A record even beyond the displayed page cannot just disappear
            # from the filtered total if it cannot be decrypted.
            conn.execute("UPDATE pilot_history SET data_encrypted='broken' WHERE character_id=? AND module='journal' AND record_id='1'", (PILOT,))
        assert owner.get(url).status_code == 503
        with pilot_app.state.db.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM pilot_history WHERE character_id=? AND module='journal'", (PILOT,)).fetchone()[0] == 2


def test_filter_rechecks_revoked_viewer_permission_after_decrypting(pilot_app, monkeypatch):
    assign(pilot_app)
    save(pilot_app, 'journal', [{'id': 99, 'date': '2026-01-01T00:00:00Z', 'ref_type': 'player_donation',
                                 'description': 'sensitive filtered result'}])
    entered, release = threading.Event(), threading.Event()
    original = pilots.decrypt_json
    def slow(settings, ciphertext):
        value = original(settings, ciphertext)
        if isinstance(value, dict) and value.get('description') == 'sensitive filtered result':
            entered.set(); assert release.wait(5)
        return value
    monkeypatch.setattr(pilots, 'decrypt_json', slow)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.get, f'/api/pilots/{PILOT}/data/journal?journal_filter=donations')
        assert entered.wait(5)
        with pilot_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test' AND corporation_id=?", (CORP,))
        release.set()
        result = future.result(timeout=5)
        assert result.status_code == 404 and 'sensitive filtered result' not in result.text


def test_skill_queue_sorted_globally_before_pagination_and_unknown_positions_last(pilot_app):
    rows = [{'skill_id': 3300 + i, 'queue_position': i, 'finished_level': (i % 5) + 1} for i in reversed(range(60))]
    rows.extend([{'skill_id': 1111}, {'skill_id': 2222, 'queue_position': -1},
                 {'skill_id': 3333, 'queue_position': 10}, {'skill_id': 4444, 'queue_position': True}])
    save(pilot_app, 'skillqueue', rows)
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        url = f'/api/pilots/{PILOT}/data/skillqueue'
        page1 = owner.get(url + '?limit=50').json()
        page2 = owner.get(url + '?limit=50&offset=50').json()
        all_rows = page1['items'] + page2['items']
        assert page1['total'] == page2['total'] == len(rows)
        assert [row['queue_position'] for row in all_rows[:61]] == sorted([*range(60), 10])
        assert [row['skill_id'] for row in all_rows if row.get('queue_position') == 10] == [3310, 3333]
        assert [row['skill_id'] for row in all_rows[-3:]] == [1111, 2222, 4444]
    with pilot_app.state.db.connection() as conn:
        ciphertext = conn.execute("SELECT data_encrypted FROM pilot_snapshots WHERE character_id=? AND module='skillqueue'", (PILOT,)).fetchone()[0]
    assert pilot_sync.decrypt_json(pilot_app.state.settings, ciphertext) == rows


def test_current_structure_lookup_is_opt_in_known_only_and_requires_extra_scope(pilot_app, monkeypatch):
    assign(pilot_app, category='pilot_location')
    structure = 2**53 + 123
    save(pilot_app, 'location', {'solar_system_id': 30000142, 'structure_id': structure})
    calls = []
    monkeypatch.setattr(sso, 'refresh_pilot', lambda _s, _d, _id, scope: f'token:{scope}')
    def get(_s, path, token, params=None):
        calls.append((path, token))
        return {'name': 'Known accessible structure', 'owner_id': 77, 'solar_system_id': 30000142}, {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(pilot_app, base_url='https://example.test') as reader:
        switch_session(reader, pilot_app, 'reader')
        profile = reader.get(f'/api/pilots/{PILOT}').json()
        module = next(m for c in profile['categories'] for m in c['modules'] if m['key'] == 'location')
        assert next(d for d in module['details'] if d['key'] == 'location_structure')['available']
        assert reader.get(f'/api/pilots/{PILOT}/data/location').json()['items']['structure_id'] == str(structure)
        assert not calls
        url = f'/api/pilots/{PILOT}/details/location_structure/'
        assert reader.post(url + str(structure + 1), headers=csrf(reader)).status_code == 404
        assert not calls
        result = reader.post(url + str(structure), headers=csrf(reader))
        assert result.status_code == 200 and result.json()['items']['name'] == 'Known accessible structure'
        assert calls == [(f'/universe/structures/{structure}', 'token:esi-universe.read_structures.v1')]
        assert reader.post(url + str(structure), headers=csrf(reader)).status_code == 200
        assert len(calls) == 1
        save(pilot_app, 'location', {'solar_system_id': 30000142, 'structure_id': structure + 1})
        assert reader.post(url + str(structure), headers=csrf(reader)).status_code == 404
        with pilot_app.state.db.connection() as conn:
            conn.execute('UPDATE pilot_authorizations SET scopes=? WHERE character_id=?',
                         (json.dumps([PILOT_MODULES['location'].scope]), PILOT))
        assert reader.post(url + str(structure + 1), headers=csrf(reader)).status_code == 403
        assert len(calls) == 1
    assert not pilot_details.PILOT_DETAILS['location_structure'].auto


@pytest.mark.parametrize('change', ['extra_scope', 'parent'])
def test_structure_lookup_rechecks_parent_and_scope_after_upstream_response(pilot_app, monkeypatch, change):
    assign(pilot_app, category='pilot_location')
    save(pilot_app, 'location', {'solar_system_id': 30000142, 'structure_id': 12345})
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    def get(*_args):
        entered.set(); assert release.wait(5)
        return {'name': 'must not leak old structure'}, {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.post, f'/api/pilots/{PILOT}/details/location_structure/12345', headers=csrf(reader))
        assert entered.wait(5)
        if change == 'extra_scope':
            with pilot_app.state.db.connection() as conn:
                conn.execute('UPDATE pilot_authorizations SET scopes=? WHERE character_id=?',
                             (json.dumps([PILOT_MODULES['location'].scope]), PILOT))
        else:
            save(pilot_app, 'location', {'solar_system_id': 30000142, 'structure_id': 54321})
        release.set()
        result = future.result(timeout=5)
        assert result.status_code in (403, 404) and 'must not leak old structure' not in result.text


def test_unavailable_structure_name_does_not_hide_location_or_invent_name(pilot_app, monkeypatch):
    save(pilot_app, 'location', {'solar_system_id': 30000142, 'structure_id': 12345})
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    def deny(*_):
        raise sso.ExternalError('ESI denied', status=403, http_status=403)
    monkeypatch.setattr(sso, 'esi_get', deny)
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        response = owner.post(f'/api/pilots/{PILOT}/details/location_structure/12345', headers=csrf(owner))
        assert response.status_code == 403
        location = owner.get(f'/api/pilots/{PILOT}/data/location').json()['items']
        assert location == {'solar_system_id': 30000142, 'structure_id': 12345}


@pytest.mark.parametrize('response', [{}, {'name': ''}, {'name': '   '}, {'name': 123}, {'name': 'x' * 201}])
def test_invalid_structure_response_cannot_be_cached_as_a_resolved_name(pilot_app, monkeypatch, response):
    save(pilot_app, 'location', {'solar_system_id': 30000142, 'structure_id': 12345})
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: (response, {}))
    with TestClient(pilot_app, base_url='https://example.test') as owner:
        switch_session(owner, pilot_app, 'owner')
        result = owner.post(f'/api/pilots/{PILOT}/details/location_structure/12345', headers=csrf(owner))
        assert result.status_code == 503
        assert owner.get(f'/api/pilots/{PILOT}/data/location').json()['items']['structure_id'] == 12345
    with pilot_app.state.db.connection() as conn:
        row = conn.execute("SELECT status,data_encrypted FROM pilot_details WHERE character_id=? AND kind='location_structure' AND record_id='12345'", (PILOT,)).fetchone()
        assert row['status'] == 'error' and row['data_encrypted'] is None


def test_malformed_structure_refresh_preserves_last_good_name_with_warning(pilot_app, monkeypatch):
    save(pilot_app, 'location', {'solar_system_id': 30000142, 'structure_id': 12345})
    monkeypatch.setattr(sso, 'refresh_pilot', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ({'name': 'Verified name'}, {}))
    db, settings = pilot_app.state.db, pilot_app.state.settings
    with sso.source_lock(PILOT):
        initial = pilot_details.get_detail(db, settings, PILOT, 'location_structure', '12345', refresh_cached=True)
    assert initial['items']['name'] == 'Verified name'
    with db.connection() as conn:
        original = conn.execute("SELECT data_encrypted FROM pilot_details WHERE character_id=? AND kind='location_structure' AND record_id='12345'", (PILOT,)).fetchone()[0]
        conn.execute("UPDATE pilot_details SET next_allowed_at=0 WHERE character_id=? AND kind='location_structure'", (PILOT,))
        conn.execute('DELETE FROM app_metadata WHERE key=?', (f'pilot_detail_next:{PILOT}',))
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ({'name': ' '}, {}))
    with sso.source_lock(PILOT):
        result = pilot_details.get_detail(db, settings, PILOT, 'location_structure', '12345', refresh_cached=True)
    assert result['status'] == 'error' and result['last_error']
    assert result['items']['name'] == 'Verified name'
    with db.connection() as conn:
        row = conn.execute("SELECT data_encrypted,status FROM pilot_details WHERE character_id=? AND kind='location_structure' AND record_id='12345'", (PILOT,)).fetchone()
        assert row['data_encrypted'] == original and row['status'] == 'error'


def test_queue_and_skills_are_independently_authorized_and_missing_snapshot_is_not_zero(pilot_app):
    queue = [{'skill_id': 3300, 'queue_position': 0, 'finished_level': 5}]
    skills = {'skills': [{'skill_id': 3300, 'trained_skill_level': 3, 'active_skill_level': 3}], 'total_sp': 12345}
    save(pilot_app, 'skillqueue', queue)
    assign(pilot_app, category='pilot_skills')
    with TestClient(pilot_app, base_url='https://example.test') as owner, TestClient(pilot_app, base_url='https://example.test') as reader, TestClient(pilot_app, base_url='https://example.test') as stranger:
        switch_session(owner, pilot_app, 'owner'); switch_session(reader, pilot_app, 'reader'); switch_session(stranger, pilot_app, 'stranger')
        base = f'/api/pilots/{PILOT}/data/'
        assert stranger.get(base + 'skillqueue').status_code == 404
        assert reader.get(base + 'skillqueue').json()['items'] == queue
        assert reader.get(base + 'skills').json()['items'] is None  # waiting, not a level-zero snapshot
        save(pilot_app, 'skills', skills)
        assert reader.get(base + 'skills').json()['items'] == skills
        with pilot_app.state.db.connection() as conn:
            # Consent to the queue alone must not authorize the skill snapshot.
            conn.execute('UPDATE pilot_authorizations SET scopes=? WHERE character_id=?',
                         (json.dumps([PILOT_MODULES['skillqueue'].scope]), PILOT))
        assert reader.get(base + 'skillqueue').json()['items'] == queue
        assert reader.get(base + 'skills').status_code == 403
        assert owner.get(base + 'skills').status_code == 403
        assert next(m for c in owner.get(f'/api/pilots/{PILOT}').json()['categories'] for m in c['modules'] if m['key'] == 'skills')['status'] == 'no_scope'
        with pilot_app.state.db.connection() as conn:
            conn.execute('UPDATE pilot_authorizations SET scopes=? WHERE character_id=?',
                         (json.dumps([PILOT_MODULES['skillqueue'].scope, PILOT_MODULES['skills'].scope]), PILOT))
            conn.execute("UPDATE pilot_snapshots SET status='forbidden' WHERE character_id=? AND module='skills'", (PILOT,))
        assert reader.get(base + 'skills').json()['items'] is None
        assert reader.get(base + 'skillqueue').json()['items'] == queue
        with pilot_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_assignments WHERE user_id='reader' AND role_id='private-test' AND corporation_id=?", (CORP,))
        assert reader.get(base + 'skills').status_code == 404
        assert reader.get(base + 'skillqueue').status_code == 404


def test_skill_snapshot_scope_revoked_during_decryption_cannot_leak(pilot_app, monkeypatch):
    save(pilot_app, 'skills', {'skills': [{'skill_id': 3300, 'trained_skill_level': 3}], 'total_sp': 12345})
    save(pilot_app, 'skillqueue', [{'skill_id': 3300, 'queue_position': 0, 'finished_level': 5}])
    assign(pilot_app, category='pilot_skills')
    entered, release = threading.Event(), threading.Event()
    original = pilots.decrypt_json
    def slow(settings, ciphertext):
        value = original(settings, ciphertext)
        if isinstance(value, dict) and value.get('total_sp') == 12345:
            entered.set(); assert release.wait(5)
        return value
    monkeypatch.setattr(pilots, 'decrypt_json', slow)
    with TestClient(pilot_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, pilot_app, 'reader')
        future = pool.submit(reader.get, f'/api/pilots/{PILOT}/data/skills')
        assert entered.wait(5)
        with pilot_app.state.db.connection() as conn:
            conn.execute('UPDATE pilot_authorizations SET scopes=? WHERE character_id=?',
                         (json.dumps([PILOT_MODULES['skillqueue'].scope]), PILOT))
        release.set()
        result = future.result(timeout=5)
        assert result.status_code == 403 and '12345' not in result.text
        assert reader.get(f'/api/pilots/{PILOT}/data/skillqueue').status_code == 200
