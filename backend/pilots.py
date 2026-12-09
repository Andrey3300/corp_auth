"""Authorization and presentation helpers for character pages.

Personal access is separate from corporation membership. The current disclosed
policy permits MFA-verified superadmin and explicitly assigned group roles to
review connected applicants regardless of their current corporation. Older
consents keep their original corporation-scoped policy until reauthorization.
"""
from __future__ import annotations

import json
import time
from fastapi import HTTPException

from .config import Settings
from .db import Database
from .pilot_catalog import (CURRENT_SHARING_POLICY, HISTORY_IDENTITIES, LEGACY_SHARING_POLICY,
                            MEMBERSHIP_TRUST_SECONDS, PILOT_CATEGORIES, PILOT_MODULES, details_for_module)
from .pilot_sync import decrypt_json, migrate_legacy_history
from .security import Principal, permissions_for, require_admin
from .sso import ExternalError

# Public ESI membership may itself be cached; this is not an instant revocation.
JS_SAFE_INTEGER = 2**53 - 1

# These are ESI ref_type values, not conclusions about who owns either party.
# Keep the group explicit: new/unknown ESI types remain visible under "all" and
# "without_bounty" rather than being silently guessed as a transfer or bounty.
JOURNAL_BOUNTY_TYPES = frozenset({
    'bounty', 'bounty_prize', 'bounty_prizes', 'bounty_prize_corporation_tax',
    'bounty_reimbursement', 'bounty_surcharge', 'npc_bounty_security_tax',
})
JOURNAL_CORPORATE_TRANSFERS = frozenset({
    'corporation_payment', 'corporation_account_withdrawal', 'corporation_account_deposit',
})
JOURNAL_FILTERS = frozenset({'all', 'donations', 'corporate_transfers', 'bounty', 'without_bounty'})


def journal_matches(item, selection: str) -> bool:
    ref_type = item.get('ref_type') if isinstance(item, dict) else None
    if not isinstance(ref_type, str):
        ref_type = None
    if selection == 'donations':
        return ref_type == 'player_donation'
    if selection == 'corporate_transfers':
        return ref_type in JOURNAL_CORPORATE_TRANSFERS
    if selection == 'bounty':
        return ref_type in JOURNAL_BOUNTY_TYPES
    if selection == 'without_bounty':
        return ref_type not in JOURNAL_BOUNTY_TYPES
    return selection == 'all'


def queue_in_position_order(data: list) -> list:
    """Sort the entire saved queue before pagination; preserve ambiguous ties."""
    def position(item):
        value = item.get('queue_position') if isinstance(item, dict) else None
        return (0, value) if type(value) is int and value >= 0 else (1, 0)
    return sorted(data, key=position)  # Python's sort is stable for equal/missing positions.


def browser_numbers(value):
    # ESI IDs are int64; JSON numbers above 2**53-1 silently lose digits in JS.
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > JS_SAFE_INTEGER:
        return str(value)
    if isinstance(value, list):
        return [browser_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key: browser_numbers(item) for key, item in value.items()}
    return value


def _admin_mfa(principal: Principal) -> None:
    if principal.is_admin:
        require_admin(principal)


# This exact predicate is shared by direct access and the directory. Group
# personal roles cover *linked and consented* site characters under the current
# disclosure, not arbitrary EVE characters. Corporation-scoped roles and all
# legacy consents retain the prior checked-affiliation boundary.
_ROLE_SCOPE_SQL = '''(
    (ra.corporation_id IS NULL AND a.sharing_policy=:current_policy)
    OR (a.sharing_policy IN (:legacy_policy,:current_policy)
        AND a.consent_corporation_id IS NOT NULL
        AND a.consent_corporation_id=c.corporation_id
        AND a.verified_corporation_id=c.corporation_id
        AND a.corporation_checked_at BETWEEN :trust_lower AND :trust_upper
        AND (ra.corporation_id=c.corporation_id OR
             (ra.corporation_id IS NULL AND EXISTS
                 (SELECT 1 FROM corporations co WHERE co.id=c.corporation_id))))
)'''


def _visibility_params(principal: Principal) -> dict:
    now = int(time.time())
    return {'viewer': principal.user_id, 'current_policy': CURRENT_SHARING_POLICY,
            'legacy_policy': LEGACY_SHARING_POLICY, 'trust_lower': now - MEMBERSHIP_TRUST_SECONDS,
            'trust_upper': now + 60, 'admin': int(principal.is_admin)}


def role_categories(db: Database, principal: Principal, char_id: int) -> set[str]:
    """Current consent + assigned category; superadmin has current-policy access."""
    _admin_mfa(principal)
    params = {**_visibility_params(principal), 'character': char_id}
    with db.connection() as conn:
        auth = conn.execute('''SELECT a.state,a.sharing_policy FROM characters c
                               JOIN pilot_authorizations a ON a.character_id=c.id WHERE c.id=:character''',
                            params).fetchone()
        if not auth or auth['state'] != 'ready':
            return set()
        if principal.is_admin and auth['sharing_policy'] == CURRENT_SHARING_POLICY:
            return set(PILOT_CATEGORIES)
        rows = conn.execute(f'''SELECT DISTINCT rp.permission FROM characters c
                                JOIN pilot_authorizations a ON a.character_id=c.id
                                JOIN role_assignments ra ON ra.user_id=:viewer
                                JOIN role_permissions rp ON rp.role_id=ra.role_id
                                WHERE c.id=:character AND a.state='ready' AND {_ROLE_SCOPE_SQL}''', params).fetchall()
    return {row['permission'] for row in rows if row['permission'] in PILOT_CATEGORIES}


def directory(db: Database, settings: Settings, principal: Principal, offset: int, limit: int, query: str = '') -> dict:
    """Discover linked/consented pilots using the same scope as direct access.

    MFA-verified admins can also find site identities with no personal grant.
    Search is local, literal and case-folded; it does not call ESI.
    """
    _admin_mfa(principal)
    placeholders = ','.join(f':category{i}' for i in range(len(PILOT_CATEGORIES)))
    cte = f'''WITH candidates AS (
                SELECT c.id,c.name,c.corporation_id,c.corporation_name,c.user_id,a.sharing_policy,
                    CASE WHEN :enabled AND a.state='ready' AND (
                        (:admin AND a.sharing_policy=:current_policy) OR
                        EXISTS (SELECT 1 FROM role_assignments ra
                                JOIN role_permissions rp ON rp.role_id=ra.role_id
                                WHERE ra.user_id=:viewer AND rp.permission IN ({placeholders})
                                  AND {_ROLE_SCOPE_SQL}))
                    THEN 1 ELSE 0 END AS role_visible
                FROM characters c LEFT JOIN pilot_authorizations a ON a.character_id=c.id
              )'''
    condition = '''FROM candidates WHERE (user_id=:viewer OR role_visible=1 OR :admin)
                   AND (:needle='' OR instr(casefold(name),:needle)>0 OR instr(CAST(id AS TEXT),:needle)>0)'''
    params = {**_visibility_params(principal), 'enabled': int(settings.pilot_data_enabled),
              'needle': query.strip().casefold(), 'limit': limit, 'offset': offset,
              **{f'category{i}': name for i, name in enumerate(PILOT_CATEGORIES)}}
    with db.connection() as conn:
        # SQLite's built-in lower() handles only ASCII. Names can be Unicode.
        conn.create_function('casefold', 1, lambda text: (text or '').casefold(), deterministic=True)
        conn.execute('BEGIN')
        total = conn.execute(f'{cte} SELECT COUNT(*) {condition}', params).fetchone()[0]
        rows = conn.execute(f'''{cte} SELECT * {condition}
                                ORDER BY name COLLATE NOCASE,id LIMIT :limit OFFSET :offset''', params).fetchall()
    items = []
    for row in rows:
        owned = row['user_id'] == principal.user_id
        visibility = ('owner' if owned else
                      'admin' if row['role_visible'] and principal.is_admin and row['sharing_policy'] == CURRENT_SHARING_POLICY else
                      'role' if row['role_visible'] else 'site_admin')
        items.append({'id': row['id'], 'name': row['name'], 'corporation_id': row['corporation_id'],
                      'corporation_name': row['corporation_name'], 'owned': owned, 'visibility': visibility})
    return {'items': browser_numbers(items), 'total': total, 'offset': offset}


def pilot_context(db: Database, settings: Settings, principal: Principal, char_id: int) -> dict:
    _admin_mfa(principal)
    with db.connection() as conn:
        char = conn.execute('SELECT id,user_id,name,corporation_id,corporation_name FROM characters WHERE id=?', (char_id,)).fetchone()
        rows = conn.execute("SELECT corporation_id,data,observed_at FROM records WHERE module='members' AND record_id=?",
                            (str(char_id),)).fetchall()
        corp_names = {r['id']: r['name'] for r in conn.execute('SELECT id,name FROM corporations').fetchall()}
    if char and char['user_id'] == principal.user_id:
        return {'id': char_id, 'name': char['name'], 'corporation_id': char['corporation_id'],
                'corporation_name': char['corporation_name'], 'owned': True, 'linked': True}
    categories = role_categories(db, principal, char_id) if settings.pilot_data_enabled else set()
    if char and categories:
        # Current-policy group roles and superadmin also reach applicants who
        # have never appeared in any registered corporation's roster.
        return {'id': char_id, 'name': char['name'], 'corporation_id': char['corporation_id'],
                'corporation_name': char['corporation_name'], 'owned': False, 'linked': True}
    for row in rows:
        permissions = permissions_for(db, principal, row['corporation_id'])
        # An assigned personal role can see the roster identity only in the
        # consented corporation, never a different corporation's roster.
        if 'members' not in permissions and not categories:
            continue
        if 'members' not in permissions and (not char or char['corporation_id'] != row['corporation_id']):
            continue
        try:
            item = json.loads(row['data'])
        except (ValueError, TypeError):
            item = {}
        # SSO-confirmed names can fill a missing ESI universe/names result.
        # This changes presentation only, not the roster or membership check.
        return {'id': char_id, 'name': str(item.get('name') or (char['name'] if char else '') or f'Персонаж #{char_id}')[:200],
                'corporation_id': row['corporation_id'], 'corporation_name': corp_names.get(row['corporation_id']),
                'owned': False, 'linked': bool(char), 'observed_at': row['observed_at']}
    if char and principal.is_admin:
        # The same MFA-protected admin can already see these identities in
        # /api/admin/users. Do not grant a single private category here.
        return {'id': char_id, 'name': char['name'], 'corporation_id': char['corporation_id'],
                'corporation_name': char['corporation_name'], 'owned': False, 'linked': True,
                'site_identity_only': True}
    # Do not reveal whether another user's character exists to other users.
    raise HTTPException(404, 'Пилот не найден или недоступен')


def authorized_categories(db: Database, principal: Principal, char_id: int, context: dict) -> set[str]:
    return set(PILOT_CATEGORIES) if context['owned'] else role_categories(db, principal, char_id)


def profile(db: Database, settings: Settings, principal: Principal, char_id: int) -> dict:
    context = pilot_context(db, settings, principal, char_id)
    categories = authorized_categories(db, principal, char_id, context) if settings.pilot_data_enabled else set()
    with db.connection() as conn:
        auth = conn.execute('''SELECT scopes,state,updated_at,sharing_policy,consent_corporation_id,
                               verified_corporation_id,corporation_checked_at FROM pilot_authorizations WHERE character_id=?''', (char_id,)).fetchone()
        states = {r['module']: r for r in conn.execute('SELECT * FROM pilot_snapshots WHERE character_id=?', (char_id,)).fetchall()}
    scopes = set(json.loads(auth['scopes'])) if auth and auth['state'] == 'ready' else set()
    sections = []
    for category, (label, _description) in PILOT_CATEGORIES.items():
        if category not in categories:
            continue
        modules = []
        for module in PILOT_MODULES.values():
            if module.category != category:
                continue
            state = states.get(module.key)
            if not auth:
                status = 'no_consent'
            elif auth['state'] != 'ready':
                status = 'reauthorize'
            elif module.scope not in scopes:
                status = 'no_scope'
            else:
                status = state['status'] if state else 'waiting'
            modules.append({'key': module.key, 'label': module.label, 'status': status,
                            'last_success': state['last_success'] if state else None,
                            'last_error': state['last_error'] if state else None,
                            'next_allowed_at': state['next_allowed_at'] if state else None,
                            'complete': bool(state['complete']) if state else False,
                            'history': module.key in HISTORY_IDENTITIES,
                            'details': details_for_module(module.key, scopes),
                            'note': module.note})
        sections.append({'id': category, 'label': label, 'modules': modules})
    sharing = None
    if context['owned'] and auth and auth['state'] == 'ready':
        checked = auth['corporation_checked_at']
        if auth['sharing_policy'] == CURRENT_SHARING_POLICY:
            # Group-wide recruitment access does not depend on current corp.
            sharing = 'ready'
        elif not auth['consent_corporation_id'] or not auth['verified_corporation_id'] or not checked:
            sharing = 'unverified'
        elif (auth['consent_corporation_id'] != auth['verified_corporation_id'] or
              auth['verified_corporation_id'] != context['corporation_id']):
            sharing = 'changed'
        elif checked > int(time.time()) + 60 or checked < int(time.time()) - MEMBERSHIP_TRUST_SECONDS:
            sharing = 'stale'
        else:
            sharing = 'ready'
    # Only the owner and MFA-protected superadmin get the grant diagnostic;
    # other users must not discover another user's unconsented identity.
    diagnostic = None
    if principal.is_admin and not context['owned']:
        if not auth:
            diagnostic = 'no_consent'
        elif auth['state'] != 'ready':
            diagnostic = 'reauthorize'
        elif auth['sharing_policy'] != CURRENT_SHARING_POLICY:
            diagnostic = 'legacy_policy'
    return {'pilot': context, 'enabled': settings.pilot_data_enabled, 'categories': sections,
            'worker_enabled': settings.start_worker,
            'authorized': bool(auth and auth['state'] == 'ready') if context['owned'] else None,
            'authorization_state': auth['state'] if auth and context['owned'] else None,
            'sharing_state': sharing, 'authorization_diagnostic': diagnostic,
            'legacy_sharing': bool(auth and auth['sharing_policy'] != CURRENT_SHARING_POLICY)
                              if (context['owned'] or principal.is_admin) else None,
            'access_type': ('owner' if context['owned'] else
                            'admin' if principal.is_admin and auth and auth['sharing_policy'] == CURRENT_SHARING_POLICY and categories else
                            'role' if categories else 'identity')}


def authorize_module(db: Database, settings: Settings, principal: Principal, char_id: int, module_name: str):
    """Validate the current session's role, consent and scope without decrypting."""
    if not settings.pilot_data_enabled:
        raise HTTPException(404, 'Личные данные отключены')
    module = PILOT_MODULES.get(module_name)
    if not module:
        raise HTTPException(404, 'Раздел не найден')
    context = pilot_context(db, settings, principal, char_id)
    if module.category not in authorized_categories(db, principal, char_id, context):
        raise HTTPException(404, 'Раздел недоступен')
    with db.connection() as conn:
        auth = conn.execute('SELECT scopes,state FROM pilot_authorizations WHERE character_id=?', (char_id,)).fetchone()
    if not auth or auth['state'] != 'ready' or module.scope not in json.loads(auth['scopes']):
        raise HTTPException(403, 'Нет действующего согласия для раздела')
    return module, context


def module_data(db: Database, settings: Settings, principal: Principal, char_id: int,
                module_name: str, offset: int, limit: int, journal_filter: str = 'all') -> dict:
    module, _context = authorize_module(db, settings, principal, char_id, module_name)
    if journal_filter not in JOURNAL_FILTERS or (module_name != 'journal' and journal_filter != 'all'):
        raise HTTPException(400, 'Неизвестный фильтр журнала')
    with db.connection() as conn:
        row = conn.execute('SELECT * FROM pilot_snapshots WHERE character_id=? AND module=?', (char_id, module_name)).fetchone()
    if not row or not row['data_encrypted'] or row['status'] == 'forbidden':
        return {'items': None, 'total': None, 'offset': offset, 'complete': False,
                'status': row['status'] if row else 'waiting'}
    try:
        if module_name in HISTORY_IDENTITIES:
            migrate_legacy_history(db, settings, char_id, module)
            with db.connection() as conn:
                if module_name == 'journal' and journal_filter != 'all':
                    # ref_type is encrypted. Stream the ENTIRE saved archive in
                    # stable order and apply the filter before offset/limit.
                    # Do not add a plaintext type index or persist derived tags.
                    # The caller holds the per-character snapshot lock; count and
                    # page therefore describe the same local snapshot. This can
                    # take longer as an archive grows and never contacts ESI.
                    total, result = 0, []
                    records = conn.execute('''SELECT data_encrypted FROM pilot_history
                                              WHERE character_id=? AND module=?
                                              ORDER BY sort_key DESC,record_id DESC''', (char_id, module_name))
                    for record in records:
                        item = decrypt_json(settings, record['data_encrypted'])
                        if journal_matches(item, journal_filter):
                            if offset <= total < offset + limit:
                                result.append(item)
                            total += 1
                else:
                    total = conn.execute('SELECT COUNT(*) AS n FROM pilot_history WHERE character_id=? AND module=?',
                                         (char_id, module_name)).fetchone()['n']
                    records = conn.execute('''SELECT data_encrypted FROM pilot_history WHERE character_id=? AND module=?
                                              ORDER BY sort_key DESC,record_id DESC LIMIT ? OFFSET ?''',
                                           (char_id, module_name, limit, offset)).fetchall()
                    result = [decrypt_json(settings, item['data_encrypted']) for item in records]
        else:
            data = decrypt_json(settings, row['data_encrypted'])
            if module_name == 'skillqueue' and isinstance(data, list):
                data = queue_in_position_order(data)
            total = len(data) if isinstance(data, list) else None
            result = data[offset:offset + limit] if isinstance(data, list) else data
    except ExternalError as exc:
        raise HTTPException(503, exc.message) from exc
    return {'items': browser_numbers(result), 'total': total, 'offset': offset, 'complete': bool(row['complete']),
            'status': row['status'], 'last_success': row['last_success'], 'last_error': row['last_error'],
            **({'journal_filter': journal_filter} if module_name == 'journal' else {})}
