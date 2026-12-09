# APP_BUILD is the frontend/backend compatibility marker. A backend-only patch
# uses APP_REVISION without forcing a rebuild of the unchanged frontend.
APP_BUILD = 'korpus-pilot-4'
APP_REVISION = 'korpus-pilot-4a'

from .pilot_catalog import PILOT_PERMISSIONS
from .corporate_catalog import EXTENDED_PERMISSIONS

MEMBERS_SCOPE = 'esi-corporations.read_corporation_membership.v1'
CONTRACTS_SCOPE = 'esi-contracts.read_corporation_contracts.v1'
STRUCTURES_SCOPE = 'esi-corporations.read_structures.v1'
POS_SCOPE = 'esi-corporations.read_starbases.v1'
WALLET_SCOPE = 'esi-wallet.read_corporation_wallets.v1'

# Scopes and read-only endpoints are explicit, never user-controlled URLs.
MODULE_SCOPES = {
    'members': MEMBERS_SCOPE,
    'contracts': CONTRACTS_SCOPE,
    'citadels': STRUCTURES_SCOPE,
    'pos': POS_SCOPE,
    'wallets': WALLET_SCOPE,
    'journal': WALLET_SCOPE,
    'transactions': WALLET_SCOPE,
}
# Minimum local intervals between accepted snapshots, not CCP's cache TTLs.
# Contracts and balances are deliberately polled every 15 min (ESI cache: 5 min).
# Endpoints with a one-hour cache must not be polled every 15 minutes.
MODULE_TTL = {'members': 3600, 'contracts': 900, 'citadels': 3600, 'pos': 3600,
              'wallets': 900, 'journal': 3600, 'transactions': 3600}
MODULE_PERMISSIONS = {'members': 'members', 'contracts': 'contracts', 'citadels': 'structures',
                      'pos': 'structures', 'wallets': 'finance', 'journal': 'finance',
                      'transactions': 'finance'}
CORPORATE_PERMISSIONS = ('members', 'contracts', 'structures', 'finance') + EXTENDED_PERMISSIONS
# Personal permissions are independent of corporate modules, including members.
PERMISSIONS = CORPORATE_PERMISSIONS + PILOT_PERMISSIONS
ESI_COMPATIBILITY_DATE = '2026-11-19'
