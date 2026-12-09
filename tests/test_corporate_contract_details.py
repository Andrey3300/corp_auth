from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend import corporate_contracts, sso
from backend.constants import CONTRACTS_SCOPE
from backend.pilot_sync import decrypt_json
from tests.conftest import csrf, switch_session
from tests.test_corporate_extended import ADMIN, CORP, OTHER, READER, ext_app  # shared fixture

CONTRACT = 2**53 + 19


def prepare(app, kind='auction'):
    with app.state.db.connection() as conn:
        conn.execute("INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(?,?,?,?,?)",
                     (CORP, 'contracts', str(CONTRACT), json.dumps({'contract_id': CONTRACT, 'type': kind}), int(time.time())))
        conn.execute("INSERT INTO role_permissions(role_id,permission) VALUES('assets-role','contracts')")


def permit(app):
    with app.state.db.connection() as conn:
        conn.execute('DELETE FROM app_metadata WHERE key=?', (f'corp_contract_next:{CORP}',))
        conn.execute('UPDATE corporate_contract_details SET next_allowed_at=0 WHERE corporation_id=?', (CORP,))


def asset(identifier=42):
    return {'record_id': identifier, 'type_id': 34, 'quantity': 2, 'is_included': True, 'is_singleton': False}


def bid(identifier):
    return {'bid_id': identifier, 'bidder_id': 6, 'date_bid': '2025-01-01T00:00:00Z', 'amount': 100.5}


def test_known_contract_only_csrf_roles_cache_encryption_and_safe_ids(ext_app, monkeypatch):
    prepare(ext_app)
    calls = []
    monkeypatch.setattr(sso, 'refresh_source', lambda _s, _db, source, scope: f'{source}:{scope}')
    def get(_settings, path, token, params=None):
        calls.append((path, token, params))
        return [{**asset(2**53 + 11), 'note': 'corporate cargo'}], {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(ext_app, base_url='https://example.test') as reader, TestClient(ext_app, base_url='https://example.test') as stranger:
        switch_session(reader, ext_app, 'reader'); switch_session(stranger, ext_app, 'stranger')
        path = f'/api/corporations/{CORP}/contracts/{CONTRACT}/items'
        assert reader.post(path).status_code == 403
        assert stranger.post(path, headers=csrf(stranger)).status_code == 403
        assert reader.post(f'/api/corporations/{CORP}/contracts/{CONTRACT + 1}/items', headers=csrf(reader)).status_code == 404
        assert reader.post(f'/api/corporations/{OTHER}/contracts/{CONTRACT}/items', headers=csrf(reader)).status_code == 403
        assert reader.post(f'/api/corporations/{CORP}/contracts/{CONTRACT}/remove', headers=csrf(reader)).status_code == 404
        assert calls == []
        result = reader.post(path, headers=csrf(reader)).json()
        assert result['items'][0]['record_id'] == str(2**53 + 11) and result['total'] == 1
        assert calls == [(f'/corporations/{CORP}/contracts/{CONTRACT}/items', f'{ADMIN}:{CONTRACTS_SCOPE}', None)]
        assert reader.post(path, headers=csrf(reader)).json() == result and len(calls) == 1
        with ext_app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM corporate_contract_details').fetchone()
            assert 'corporate cargo' not in row['data_encrypted']
            assert decrypt_json(ext_app.state.settings, row['data_encrypted'])[0]['note'] == 'corporate cargo'
            assert row['next_allowed_at'] >= row['last_success'] + 3600
            assert conn.execute("SELECT 1 FROM audit_log WHERE action='corporate.contract_detail_viewed' AND user_id='reader'").fetchone()
            conn.execute("DELETE FROM role_permissions WHERE role_id='assets-role' AND permission='contracts'")
        assert reader.post(path, headers=csrf(reader)).status_code == 403


def test_bid_pages_are_complete_paginated_to_browser_and_no_duplicate_replace(ext_app, monkeypatch):
    prepare(ext_app)
    calls = []
    monkeypatch.setattr(sso, 'refresh_source', lambda *_: 'token')
    def get(_settings, path, _token, params=None):
        calls.append(params['page'])
        return [bid(n) for n in range((params['page'] - 1) * 35 + 1, params['page'] * 35 + 1)], {'X-Pages': '2'}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(ext_app, base_url='https://example.test') as reader:
        switch_session(reader, ext_app, 'reader')
        url = f'/api/corporations/{CORP}/contracts/{CONTRACT}/bids'
        first = reader.post(url, headers=csrf(reader)).json()
        second = reader.post(url + '?offset=50&limit=50', headers=csrf(reader)).json()
        assert first['total'] == 70 and len(first['items']) == 50 and len(second['items']) == 20
        assert calls == [1, 2]
        permit(ext_app)
        monkeypatch.setattr(sso, 'esi_get', lambda *_args, **_kwargs: ([bid(1)], {'X-Pages': '2'}))
        result = reader.post(url, headers=csrf(reader)).json()
        assert result['status'] == 'error' and result['total'] == 70
        with ext_app.state.db.connection() as conn:
            state = conn.execute('SELECT * FROM corporate_contract_details').fetchone()
            assert state['next_allowed_at'] >= int(time.time()) + 3590


def test_invalid_bids_and_unexpected_item_pagination_never_masquerade_as_success(ext_app, monkeypatch):
    prepare(ext_app)
    settings = ext_app.state.settings
    for data, headers, kind in [([{'record_id': 1}], {}, 'items'),
                                ([asset(1)], {'X-Pages': '2'}, 'items'),
                                ([bid(1)], {}, 'bids'),
                                ([{**bid(1), 'amount': True}], {'X-Pages': '1'}, 'bids')]:
        monkeypatch.setattr(sso, 'esi_get', lambda *_args, d=data, h=headers, **_kwargs: (d, h))
        with pytest.raises(sso.ExternalError) as error:
            corporate_contracts._collect(settings, CORP, CONTRACT, kind, 'token')
        assert error.value.cache_until >= int(time.time()) + 3590
    with ext_app.state.db.connection() as conn:
        conn.execute("UPDATE records SET data=? WHERE corporation_id=? AND record_id=?",
                     (json.dumps({'contract_id': CONTRACT, 'type': 'courier'}), CORP, str(CONTRACT)))
    with pytest.raises(sso.ExternalError) as error:
        corporate_contracts.require_parent(ext_app.state.db, CORP, CONTRACT, 'bids')
    assert error.value.status == 404


def test_esi_403_hides_cached_data_and_transient_error_does_not_restore_it(ext_app, monkeypatch):
    prepare(ext_app)
    monkeypatch.setattr(sso, 'refresh_source', lambda *_: 'token')
    monkeypatch.setattr(sso, 'esi_get', lambda *_: ([asset()], {}))
    with TestClient(ext_app, base_url='https://example.test') as reader:
        switch_session(reader, ext_app, 'reader')
        url = f'/api/corporations/{CORP}/contracts/{CONTRACT}/items'
        assert reader.post(url, headers=csrf(reader)).json()['items'] == [asset()]
        permit(ext_app)
        def deny(*_): raise sso.ExternalError('denied', status=403)
        monkeypatch.setattr(sso, 'esi_get', deny)
        assert reader.post(url, headers=csrf(reader)).status_code == 403
        assert reader.post(url, headers=csrf(reader)).json()['items'] is None
        permit(ext_app)
        def transient(*_): raise sso.ExternalError('temporarily unavailable', status=503)
        monkeypatch.setattr(sso, 'esi_get', transient)
        assert reader.post(url, headers=csrf(reader)).status_code == 503
        assert reader.post(url, headers=csrf(reader)).json()['items'] is None
        with ext_app.state.db.connection() as conn:
            row = conn.execute('SELECT * FROM corporate_contract_details').fetchone()
            assert row['status'] == 'forbidden' and decrypt_json(ext_app.state.settings, row['data_encrypted']) == [asset()]


def test_permission_revoked_during_contract_request_cannot_disclose(ext_app, monkeypatch):
    prepare(ext_app)
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sso, 'refresh_source', lambda *_: 'token')
    def get(*_):
        entered.set(); assert release.wait(5)
        return [{**asset(), 'secret': 'do not return'}], {}
    monkeypatch.setattr(sso, 'esi_get', get)
    with TestClient(ext_app, base_url='https://example.test') as reader, ThreadPoolExecutor() as pool:
        switch_session(reader, ext_app, 'reader')
        future = pool.submit(reader.post, f'/api/corporations/{CORP}/contracts/{CONTRACT}/items', headers=csrf(reader))
        assert entered.wait(5)
        with ext_app.state.db.connection() as conn:
            conn.execute("DELETE FROM role_permissions WHERE role_id='assets-role' AND permission='contracts'")
        release.set()
        response = future.result(timeout=5)
        assert response.status_code == 403 and 'do not return' not in response.text


def test_only_two_readonly_contract_detail_paths_are_allowed(ext_app, monkeypatch):
    calls = []
    monkeypatch.setattr(sso, 'request_json', lambda method, url, **kw: calls.append((method, url)) or ([], {}))
    for kind in ('items', 'bids'):
        sso.esi_get(ext_app.state.settings, f'/corporations/{CORP}/contracts/{CONTRACT}/{kind}', 'token')
    for suffix in ('delete', 'items/1', '../items', 'accept'):
        with pytest.raises(sso.ExternalError):
            sso.esi_get(ext_app.state.settings, f'/corporations/{CORP}/contracts/{CONTRACT}/{suffix}', 'token')
    assert len(calls) == 2 and all(method == 'GET' for method, _ in calls)
