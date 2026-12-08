"""Fictional data. Never used when APP_MODE=live."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from .constants import MODULE_SCOPES, MODULE_TTL
from .db import Database, dump

DEMO_USER = 'demo-user'
CORP_ID = 987654321
LOGISTICS_ID = 987654322

MEMBERS = [
    (2110000001, 'Astra Vey'), (2110000002, 'Mara Lorne'), (2110000003, 'Kael Oris'),
    (2110000004, 'Vesper Quinn'), (2110000005, 'Taron Vale'), (2110000006, 'Elara North'),
    (2110000007, 'Riven Sol'), (2110000008, 'Soren Vahl'), (2110000009, 'Nia Ren'),
    (2110000010, 'Cassian Rook'), (2110000011, 'Lyra Solen'), (2110000012, 'Orin Vega'),
    (2110000013, 'Tessa Rayne'), (2110000014, 'Elias Voss'), (2110000015, 'Nova Kade'),
    (2110000016, 'Ari Arden'), (2110000017, 'Milo Stark'), (2110000018, 'Iris Kellan'),
    (2110000019, 'Jora Venn'), (2110000020, 'Dane Corvus'), (2110000021, 'Sia Voss'),
    (2110000022, 'Rey Kallan'), (2110000023, 'Zara Cael'), (2110000024, 'Aeron Vale'),
]
LOGISTICS_MEMBERS = [(2110000031, 'Lumen Ardent'), (2110000032, 'Vega Sol'),
                     (2110000033, 'Theo Venn'), (2110000034, 'Mira Kestrel')]


def iso(delta: timedelta = timedelta()) -> str:
    return (datetime.now(timezone.utc) + delta).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def seed(db: Database) -> None:
    now = int(time.time())
    with db.connection() as conn:
        # Keep demo edits across restarts. The two modes use separate DB files by default.
        if conn.execute('SELECT 1 FROM users WHERE id=?', (DEMO_USER,)).fetchone():
            return
        conn.execute('INSERT INTO users(id,created_at) VALUES (?,?)', (DEMO_USER, now))
        conn.execute('INSERT INTO users(id,created_at) VALUES (?,?)', ('demo-other', now))
        conn.executemany('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?)', [
            (CORP_ID, 'Aurora Expedition', 'AURX', now),
            (LOGISTICS_ID, 'Aurora Logistics', 'AURL', now),
        ])
        conn.executemany('INSERT INTO characters(id,user_id,name,corporation_id,corporation_name,is_primary,created_at) VALUES(?,?,?,?,?,?,?)', [
            (MEMBERS[0][0], DEMO_USER, MEMBERS[0][1], CORP_ID, 'Aurora Expedition', 1, now),
            (MEMBERS[1][0], DEMO_USER, MEMBERS[1][1], CORP_ID, 'Aurora Expedition', 0, now),
            (LOGISTICS_MEMBERS[0][0], DEMO_USER, LOGISTICS_MEMBERS[0][1], LOGISTICS_ID, 'Aurora Logistics', 0, now),
            (MEMBERS[2][0], 'demo-other', MEMBERS[2][1], CORP_ID, 'Aurora Expedition', 1, now),
        ])
        scopes = dump(sorted(set(MODULE_SCOPES.values())))
        conn.executemany('INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,updated_at) VALUES(?,?,?,?,?,?)', [
            (MEMBERS[0][0], CORP_ID, 'demo', scopes, 'ready', now),
            (LOGISTICS_MEMBERS[0][0], LOGISTICS_ID, 'demo', scopes, 'ready', now),
        ])
        for corp in (CORP_ID, LOGISTICS_ID):
            for module, ttl in MODULE_TTL.items():
                conn.execute('INSERT INTO sync_states(corporation_id,module,status,last_success,next_allowed_at,source_character_id,complete,revision) VALUES(?,?,?,?,?,?,1,1)',
                             (corp, module, 'ok', now - 240, now - 1,
                              MEMBERS[0][0] if corp == CORP_ID else LOGISTICS_MEMBERS[0][0]))
        for corp, members in ((CORP_ID, MEMBERS), (LOGISTICS_ID, LOGISTICS_MEMBERS)):
            for char_id, name in members:
                _record(conn, corp, 'members', char_id, {'id': char_id, 'name': name}, now)

        contracts = [
            {'contract_id': 10101801, 'type': 'courier', 'status': 'in_progress', 'issuer_id': 2110000001, 'issuer_name': 'Astra Vey', 'title': 'Доставка компонентов', 'reward': 145000000, 'date_issued': iso(timedelta(hours=-5)), 'date_expired': iso(timedelta(days=3))},
            {'contract_id': 10101802, 'type': 'item_exchange', 'status': 'outstanding', 'issuer_id': 2110000002, 'issuer_name': 'Mara Lorne', 'title': 'Поставка топлива', 'price': 287000000, 'date_issued': iso(timedelta(hours=-12)), 'date_expired': iso(timedelta(days=5))},
            {'contract_id': 10101803, 'type': 'courier', 'status': 'finished', 'issuer_id': 2110000003, 'issuer_name': 'Kael Oris', 'title': 'Корпоративная логистика', 'reward': 72000000, 'date_issued': iso(timedelta(days=-2)), 'date_expired': iso(timedelta(days=2))},
            {'contract_id': 10101804, 'type': 'item_exchange', 'status': 'outstanding', 'issuer_id': 2110000001, 'issuer_name': 'Astra Vey', 'title': 'Промышленные материалы', 'price': 535000000, 'date_issued': iso(timedelta(days=-1)), 'date_expired': iso(timedelta(days=6))},
            {'contract_id': 10101805, 'type': 'courier', 'status': 'in_progress', 'issuer_id': 2110000005, 'issuer_name': 'Taron Vale', 'title': 'Транспортный контракт', 'reward': 120000000, 'date_issued': iso(timedelta(days=-3)), 'date_expired': iso(timedelta(days=1))},
        ]
        for item in contracts:
            _record(conn, CORP_ID, 'contracts', item['contract_id'], item, now)
        citadels = [
            {'structure_id': 104000001, 'name': 'Aurora Home', 'type_name': 'Fortizar', 'system_name': 'Poinen', 'state': 'shield_vulnerable', 'fuel_expires': iso(timedelta(days=18)), 'services': [{'name': 'Market', 'state': 'online'}, {'name': 'Manufacturing', 'state': 'online'}]},
            {'structure_id': 104000002, 'name': 'Northstar Industry', 'type_name': 'Athanor', 'system_name': 'Akonoinen', 'state': 'shield_vulnerable', 'fuel_expires': iso(timedelta(days=6)), 'services': [{'name': 'Reprocessing', 'state': 'online'}]},
            {'structure_id': 104000003, 'name': 'Relay Station 04', 'type_name': 'Astrahus', 'system_name': 'Tunttaras', 'state': 'armor_reinforce', 'state_timer_end': iso(timedelta(hours=11)), 'fuel_expires': iso(timedelta(days=12)), 'services': [{'name': 'Clone Bay', 'state': 'online'}]},
        ]
        for item in citadels:
            _record(conn, CORP_ID, 'citadels', item['structure_id'], item, now)
        poses = [
            {'starbase_id': 105000001, 'name': 'POS · Akonoinen', 'type_name': 'Control Tower', 'system_name': 'Akonoinen', 'state': 'online', 'fuels': [{'type_id': 4051, 'quantity': 8600, 'name': 'Fuel blocks'}]},
            {'starbase_id': 105000002, 'name': 'POS · Poinen', 'type_name': 'Control Tower', 'system_name': 'Poinen', 'state': 'online', 'fuels': [{'type_id': 4051, 'quantity': 4300, 'name': 'Fuel blocks'}]},
        ]
        for item in poses:
            _record(conn, CORP_ID, 'pos', item['starbase_id'], item, now)
        for division, balance in [(1, 38400000000), (2, 7400000000), (3, 2680000000), (4, 980000000), (5, 0), (6, 0), (7, 0)]:
            _record(conn, CORP_ID, 'wallets', division, {'division': division, 'balance': balance}, now)
        journals = [
            {'id': 9011, 'division': 1, 'date': iso(timedelta(hours=-2)), 'ref_type': 'bounty_prize_corporation_tax', 'amount': 48500000, 'balance': 38400000000, 'description': 'Корпоративный налог'},
            {'id': 9012, 'division': 1, 'date': iso(timedelta(hours=-5)), 'ref_type': 'corporation_payment', 'amount': -120000000, 'balance': 38351500000, 'description': 'Корпоративная выплата'},
            {'id': 9013, 'division': 2, 'date': iso(timedelta(hours=-9)), 'ref_type': 'market_transaction', 'amount': 765000000, 'balance': 7400000000, 'description': 'Рыночная операция'},
            {'id': 9014, 'division': 1, 'date': iso(timedelta(days=-1)), 'ref_type': 'contract_reward', 'amount': 145000000, 'balance': 38471500000, 'description': 'Награда по контракту'},
            {'id': 9015, 'division': 3, 'date': iso(timedelta(days=-2)), 'ref_type': 'structure_upkeep', 'amount': -36000000, 'balance': 2680000000, 'description': 'Содержание структуры'},
        ]
        for item in journals:
            _record(conn, CORP_ID, 'journal', f"{item['division']}:{item['id']}", item, now)
        transactions = [
            {'transaction_id': 8001, 'division': 2, 'date': iso(timedelta(hours=-9)), 'type_id': 34, 'type_name': 'Tritanium', 'quantity': 50000000, 'unit_price': 15.3, 'is_buy': False, 'journal_ref_id': 9013},
            {'transaction_id': 8002, 'division': 1, 'date': iso(timedelta(days=-1)), 'type_id': 35, 'type_name': 'Pyerite', 'quantity': 10000000, 'unit_price': 8.2, 'is_buy': True, 'journal_ref_id': -1},
        ]
        for item in transactions:
            _record(conn, CORP_ID, 'transactions', f"{item['division']}:{item['transaction_id']}", item, now)
        # A second corporation has intentionally different data, useful to test isolation.
        _record(conn, LOGISTICS_ID, 'wallets', 1, {'division': 1, 'balance': 1250000000}, now)
        conn.execute('UPDATE sync_states SET last_snapshot_count=(SELECT COUNT(*) FROM records r '
                     'WHERE r.corporation_id=sync_states.corporation_id AND r.module=sync_states.module)')
        conn.execute('INSERT INTO role_assignments(user_id,role_id,corporation_id) VALUES(?,?,?)', ('demo-other', 'member', CORP_ID))
        conn.executemany('INSERT INTO events(corporation_id,module,kind,record_id,revision,description,created_at,delivery_state) VALUES(?,?,?,?,?,?,?,?)', [
            (CORP_ID, 'members', 'joined', str(MEMBERS[7][0]), 1, 'Soren Vahl добавлен в состав', now - 3600, 'demo'),
            (CORP_ID, 'contracts', 'changed', '10101801', 1, 'Контракт #10101801 в работе', now - 8400, 'demo'),
            (CORP_ID, 'citadels', 'changed', '104000003', 1, 'Изменилось состояние Relay Station 04', now - 17600, 'demo'),
        ])


def _record(conn, corp, module, record_id, data, now):
    conn.execute('INSERT INTO records(corporation_id,module,record_id,data,observed_at) VALUES(?,?,?,?,?)',
                 (corp, module, str(record_id), dump(data), now))
