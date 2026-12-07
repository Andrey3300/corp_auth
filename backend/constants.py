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
MODULE_TTL = {'members': 3600, 'contracts': 300, 'citadels': 3600, 'pos': 3600,
              'wallets': 300, 'journal': 3600, 'transactions': 3600}
MODULE_PERMISSIONS = {'members': 'members', 'contracts': 'contracts', 'citadels': 'structures',
                      'pos': 'structures', 'wallets': 'finance', 'journal': 'finance',
                      'transactions': 'finance'}
PERMISSIONS = ('members', 'contracts', 'structures', 'finance')
ESI_COMPATIBILITY_DATE = '2026-11-19'
