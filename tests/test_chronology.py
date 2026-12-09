from __future__ import annotations

import time
from dataclasses import replace

import pytest

from backend import corporate_sync, pilot_sync
from backend.chronology import chronological_key
from backend.corporate_catalog import EXTENDED_MODULES
from backend.main import create_app
from backend.pilot_catalog import PILOT_MODULES
from tests.conftest import make_settings


def test_chronological_keys_handle_utc_fractions_offsets_and_unknown_formats():
    whole = chronological_key('2025-01-01T00:00:00Z')
    assert whole == chronological_key('2025-01-01T00:00:00.000+00:00')
    assert whole == chronological_key('2024-12-31T19:00:00-05:00')
    assert whole == chronological_key('2025-01-01')
    ordered = [
        '2024-12-31T23:59:59.999999999999Z',
        '2025-01-01T00:00:00Z',
        '2025-01-01T02:00:00.000000001+02:00',
        '2025-01-01T00:00:00.1Z',
        '2024-12-31T19:00:00.2-05:00',
        '2025-01-01T00:00:01Z',
    ]
    assert sorted(ordered, key=chronological_key) == ordered
    assert chronological_key('2025-01-01T00:00:00.123456789012345678901Z') < \
           chronological_key('2025-01-01T00:00:00.123456789012345678902Z')
    for unknown in ('', '00000000000000000123', 'not-a-date', '2025-99-99',
                    '2025-01-01T00:00:00', '2025-01-01T00:00:00-00:00'):
        assert chronological_key(unknown) == unknown


def populated_app(tmp_path):
    settings = replace(make_settings(tmp_path / 'chronology.sqlite3'), pilot_data_enabled=True,
                       corporate_extended_enabled=True)
    app = create_app(settings)
    now = int(time.time())
    with app.state.db.connection() as conn:
        conn.execute("INSERT INTO users VALUES('owner',?)", (now,))
        conn.execute("INSERT INTO characters(id,user_id,name,is_primary,created_at) VALUES(1,'owner','pilot',1,?)", (now,))
        conn.execute("INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(1,'encrypted','[]','ready',?)", (now,))
        conn.execute("INSERT INTO corporations(id,name,ticker,created_at) VALUES(2,'test','T',?)", (now,))
    dates = [
        '2025-01-01T00:00:00Z',
        '2025-01-01T00:00:00.1Z',
        '2024-12-31T19:00:00.2-05:00',
        '2025-01-01T02:00:00.000000001+02:00',
        '2025-01-01T00:00:01Z',
        '2025-01-01',
    ]
    personal = [{'id': i, 'date': date, 'private': f'personal-{i}'} for i, date in enumerate(dates, 1)]
    corporate = [{'job_id': i, 'start_date': date, 'private': f'corporate-{i}'} for i, date in enumerate(dates, 1)]
    pilot_sync._save_snapshot(app.state.db, settings, 1, PILOT_MODULES['journal'],
                              personal, True, '', 0, None, now)
    corporate_sync._save(app.state.db, settings, 2, EXTENDED_MODULES['industry_jobs'], 1,
                         corporate, True, '', 0, None, now)
    return app, dates


def rows(app, table):
    with app.state.db.connection() as conn:
        return [tuple(row) for row in conn.execute(
            f'SELECT record_id,sort_key,data_encrypted,observed_at FROM {table} ORDER BY sort_key DESC,record_id DESC')]


def test_fresh_history_and_legacy_upgrade_keep_ciphertext_and_sort_correctly(tmp_path):
    app, dates = populated_app(tmp_path)
    expected = ['5', '3', '2', '4', '6', '1']
    for table in ('pilot_history', 'corporate_extended_history'):
        assert [row[0] for row in rows(app, table)] == expected
    with app.state.db.connection() as conn:
        # Simulate the raw date metadata written by the previous build.
        for table in ('pilot_history', 'corporate_extended_history'):
            conn.executemany(f'UPDATE {table} SET sort_key=? WHERE record_id=?',
                             [(date, str(i)) for i, date in enumerate(dates, 1)])
        conn.execute("DELETE FROM app_metadata WHERE key='history_chronology_v1'")
    before = {table: {row[0]: row[2:] for row in rows(app, table)}
              for table in ('pilot_history', 'corporate_extended_history')}
    upgraded = create_app(app.state.settings)
    for table in before:
        after = rows(upgraded, table)
        assert [row[0] for row in after] == expected
        assert {row[0]: row[2:] for row in after} == before[table]
    with upgraded.state.db.connection() as conn:
        assert conn.execute("SELECT value FROM app_metadata WHERE key='history_chronology_v1'").fetchone()[0] == '1'
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    restarted = create_app(app.state.settings)
    for table in before:
        assert rows(restarted, table) == rows(upgraded, table)


def test_failed_chronology_upgrade_rolls_back_both_histories_and_marker(tmp_path):
    app, dates = populated_app(tmp_path)
    with app.state.db.connection() as conn:
        for table in ('pilot_history', 'corporate_extended_history'):
            conn.executemany(f'UPDATE {table} SET sort_key=? WHERE record_id=?',
                             [(date, str(i)) for i, date in enumerate(dates, 1)])
        conn.execute("DELETE FROM app_metadata WHERE key='history_chronology_v1'")
        conn.execute("""CREATE TRIGGER fail_chronology BEFORE UPDATE ON corporate_extended_history
                        BEGIN SELECT RAISE(ABORT, 'simulated migration failure'); END""")
    before = {table: rows(app, table) for table in ('pilot_history', 'corporate_extended_history')}
    with pytest.raises(Exception, match='simulated migration failure'):
        create_app(app.state.settings)
    for table in before:
        assert rows(app, table) == before[table]
    with app.state.db.connection() as conn:
        assert not conn.execute("SELECT 1 FROM app_metadata WHERE key='history_chronology_v1'").fetchone()
