"""Explicit, read-only ESI catalog for consented character data.

The same catalog drives the authorization request, its disclosure, the collector
and the site permission checks. No client may choose a URL, method or scope.
"""
from __future__ import annotations

from dataclasses import dataclass


# A previously verified corporation may be used for role checks for at most
# two hours; CCP's affiliation endpoint itself can be cached for about an hour.
MEMBERSHIP_TRUST_SECONDS = 7200

# Existing grants were disclosed only to the owner's corporation's roles.
# Site-wide recruitment access is granted only after the new disclosure and a
# successful scoped CCP flow; updating the application alone never broadens it.
LEGACY_SHARING_POLICY = 'corporation_v1'
CURRENT_SHARING_POLICY = 'site_v1'


@dataclass(frozen=True)
class PilotModule:
    key: str
    label: str
    category: str
    scope: str
    path: str
    kind: str = 'list'  # list, object, scalar, pages, cursor-id
    ttl: int = 3600
    identity: str = ''
    note: str = ''


PILOT_CATEGORIES = {
    'pilot_finance': ('Личные финансы', 'Баланс, журнал и рыночные сделки персонажа.'),
    'pilot_assets': ('Личные активы', 'Имущество, размещение, доступные структуры и чертежи персонажа.'),
    'pilot_mail': ('Личная почта', 'Заголовки и содержимое писем EVE Mail.'),
    'pilot_contacts': ('Контакты и отношения', 'Контакты, метки и отношения персонажа.'),
    'pilot_skills': ('Навыки и клоны', 'Навыки, очередь, атрибуты, клоны и импланты.'),
    'pilot_activity': ('Активность', 'Контракты, рынок, производство, добыча, события и другие сведения.'),
    'pilot_location': ('Местоположение', 'Статус в сети, система и текущий корабль.'),
    'pilot_career': ('Карьера', 'Корпоративные роли, звания, медали и лояльность.'),
}

# Deliberately conservative local polling intervals. Actual cache headers can
# postpone the next request further. All paths are GET-only, and the scope
# names below do not grant writes. Planet management and other mixed scopes
# are excluded even where they have a GET endpoint.
PILOT_MODULES = {
    m.key: m for m in (
        PilotModule('wallet', 'Баланс', 'pilot_finance', 'esi-wallet.read_character_wallet.v1', 'wallet', 'scalar', 900),
        PilotModule('journal', 'Журнал кошелька', 'pilot_finance', 'esi-wallet.read_character_wallet.v1', 'wallet/journal', 'pages', 3600, 'id', 'ESI предоставляет ограниченную историю, обычно до 30 дней.'),
        PilotModule('transactions', 'Рыночные сделки', 'pilot_finance', 'esi-wallet.read_character_wallet.v1', 'wallet/transactions', 'transactions', 3600, 'transaction_id', 'История и число страниц могут быть ограничены.'),
        PilotModule('assets', 'Активы', 'pilot_assets', 'esi-assets.read_assets.v1', 'assets', 'pages', 3600, 'item_id', 'Названия, координаты и сведения о доступной структуре запрашиваются по кнопке. Местоположение может быть контейнером; в ангарах координаты обычно нулевые.'),
        PilotModule('blueprints', 'Чертежи', 'pilot_assets', 'esi-characters.read_blueprints.v1', 'blueprints', 'pages', 3600, 'item_id'),
        PilotModule('mail', 'Почта', 'pilot_mail', 'esi-mail.read_mail.v1', 'mail', 'mail', 900, 'mail_id', 'Заголовки постепенно загружаются в глубину; содержимое также сохраняется в фоне.'),
        PilotModule('mail_labels', 'Метки почты', 'pilot_mail', 'esi-mail.read_mail.v1', 'mail/labels', 'object', 3600),
        PilotModule('mail_lists', 'Почтовые рассылки', 'pilot_mail', 'esi-mail.read_mail.v1', 'mail/lists', 'list', 3600, 'mailing_list_id'),
        PilotModule('contacts', 'Контакты', 'pilot_contacts', 'esi-characters.read_contacts.v1', 'contacts', 'pages', 3600, 'contact_id'),
        PilotModule('contact_labels', 'Метки контактов', 'pilot_contacts', 'esi-characters.read_contacts.v1', 'contacts/labels', 'list', 3600, 'label_id'),
        PilotModule('standings', 'Отношения', 'pilot_contacts', 'esi-characters.read_standings.v1', 'standings', 'list', 3600),
        PilotModule('access_lists', 'Списки доступа', 'pilot_contacts', 'esi-access.read_lists.v1', 'access-lists', 'object', 3600),
        PilotModule('contact_notifications', 'Уведомления о контактах', 'pilot_contacts', 'esi-characters.read_notifications.v1', 'notifications/contacts', 'list', 3600, 'notification_id'),
        PilotModule('skills', 'Навыки', 'pilot_skills', 'esi-skills.read_skills.v1', 'skills', 'object', 3600),
        PilotModule('skillqueue', 'Очередь навыков', 'pilot_skills', 'esi-skills.read_skillqueue.v1', 'skillqueue', 'list', 3600),
        PilotModule('attributes', 'Атрибуты', 'pilot_skills', 'esi-skills.read_skills.v1', 'attributes', 'object', 3600),
        PilotModule('clones', 'Клоны', 'pilot_skills', 'esi-clones.read_clones.v1', 'clones', 'object', 3600),
        PilotModule('implants', 'Активные импланты', 'pilot_skills', 'esi-clones.read_implants.v1', 'implants', 'list', 3600),
        PilotModule('contracts', 'Личные контракты', 'pilot_activity', 'esi-contracts.read_character_contracts.v1', 'contracts', 'pages', 3600, 'contract_id', 'ESI обычно возвращает контракты за 30 дней и находящиеся в работе.'),
        PilotModule('orders', 'Активные ордера', 'pilot_activity', 'esi-markets.read_character_orders.v1', 'orders', 'list', 3600, 'order_id'),
        PilotModule('order_history', 'История ордеров', 'pilot_activity', 'esi-markets.read_character_orders.v1', 'orders/history', 'pages', 3600, 'order_id'),
        PilotModule('industry', 'Производственные работы', 'pilot_activity', 'esi-industry.read_character_jobs.v1', 'industry/jobs', 'list', 3600, 'job_id', 'Включены доступные завершённые работы; ESI ограничивает их историю.'),
        PilotModule('freelance', 'Внештатные задания', 'pilot_activity', 'esi-characters.read_freelance_jobs.v1', 'freelance-jobs', 'object', 3600),
        PilotModule('mercenary_operations', 'Операции наёмников', 'pilot_activity', 'esi-activities.read_character.v1', 'mercenary-tactical-operations', 'object', 3600),
        PilotModule('mercenary_dens', 'Логова наёмников', 'pilot_assets', 'esi-structures.read_character.v1', 'structures/mercenary-dens', 'object', 3600),
        PilotModule('campaigns', 'Военные кампании', 'pilot_activity', 'esi.activity.char:read', 'military-campaigns/objectives', 'cursor', 3600, 'id'),
        PilotModule('skinr', 'Лицензии SKINR', 'pilot_assets', 'esi.cosmetic.char:read', 'cosmetics/skinr', 'object', 3600),
        PilotModule('skinr_components', 'Компоненты SKINR', 'pilot_assets', 'esi.cosmetic.char:read', 'cosmetics/skinr/components', 'object', 3600),
        PilotModule('paragon', 'Размещения Paragon Hub', 'pilot_activity', 'esi.cosmetic.char:read', 'paragon-hub/skinr', 'cursor', 3600, 'id'),
        PilotModule('mining', 'Журнал добычи', 'pilot_activity', 'esi-industry.read_character_mining.v1', 'mining', 'pages', 3600, note='ESI предоставляет ограниченную историю добычи.'),
        PilotModule('fittings', 'Сохранённые фиттинги', 'pilot_activity', 'esi-fittings.read_fittings.v1', 'fittings', 'list', 3600, 'fitting_id'),
        PilotModule('calendar', 'Календарь', 'pilot_activity', 'esi-calendar.read_calendar_events.v1', 'calendar', 'calendar', 3600, 'event_id', 'ESI выдаёт будущие события; прошедшие накапливаются только с момента подключения.'),
        PilotModule('research', 'Исследования агентов', 'pilot_activity', 'esi-characters.read_agents_research.v1', 'agents_research', 'list', 3600),
        PilotModule('notifications', 'Уведомления EVE', 'pilot_activity', 'esi-characters.read_notifications.v1', 'notifications', 'list', 3600, 'notification_id'),
        PilotModule('killmails', 'Последние убийства и потери', 'pilot_activity', 'esi-killmails.read_killmails.v1', 'killmails/recent', 'pages', 3600, 'killmail_id'),
        PilotModule('online', 'Статус в сети', 'pilot_location', 'esi-location.read_online.v1', 'online', 'object', 900),
        PilotModule('location', 'Местоположение', 'pilot_location', 'esi-location.read_location.v1', 'location', 'object', 900),
        PilotModule('ship', 'Текущий корабль', 'pilot_location', 'esi-location.read_ship_type.v1', 'ship', 'object', 900),
        PilotModule('fleet', 'Флот', 'pilot_location', 'esi-fleets.read_fleet.v1', 'fleet', 'object', 900, note='ESI может не возвращать данные, когда персонаж не находится во флоте.'),
        PilotModule('fatigue', 'Усталость от прыжков', 'pilot_location', 'esi-characters.read_fatigue.v1', 'fatigue', 'object', 3600),
        PilotModule('fw_stats', 'Фракционные войны', 'pilot_career', 'esi-characters.read_fw_stats.v1', 'fw/stats', 'object', 3600),
        PilotModule('roles', 'Игровые роли', 'pilot_career', 'esi-characters.read_corporation_roles.v1', 'roles', 'object', 3600),
        PilotModule('titles', 'Корпоративные звания', 'pilot_career', 'esi-characters.read_titles.v1', 'titles', 'list', 3600, 'title_id'),
        PilotModule('medals', 'Медали', 'pilot_career', 'esi-characters.read_medals.v1', 'medals', 'list', 3600),
        PilotModule('loyalty', 'Очки лояльности', 'pilot_career', 'esi-characters.read_loyalty.v1', 'loyalty/points', 'list', 3600),
    )
}

# Required top-level fields of object snapshots from the pinned ESI schema.
# Empty optional objects (for example fatigue and roles) remain valid. This is
# deliberately only a shallow sanity check, not full OpenAPI validation.
OBJECT_REQUIRED_FIELDS = {
    'access_lists': {'access_lists': list},
    'skills': {'skills': list, 'total_sp': int},
    'attributes': {key: int for key in ('charisma', 'intelligence', 'memory', 'perception', 'willpower')},
    'clones': {'jump_clones': list},
    'freelance': {'freelance_jobs': list},
    'mercenary_operations': {'operations': list},
    'mercenary_dens': {'mercenary_dens': list},
    'skinr': {'licenses': list},
    'skinr_components': {'licenses': list},
    'online': {'online': bool},
    'location': {'solar_system_id': int},
    'ship': {'ship_type_id': int, 'ship_item_id': int, 'ship_name': str},
    'fleet': {'fleet_id': int, 'wing_id': int, 'squad_id': int, 'role': str, 'fleet_boss_id': int},
    'fw_stats': {'kills': dict, 'victory_points': dict},
}


@dataclass(frozen=True)
class PilotDetail:
    key: str
    label: str
    module: str
    path: str                 # fixed relative character path, or fixed public path
    id_field: str
    result_kind: str          # object or list (none of these use X-Pages)
    array_field: str = ''     # parent array inside a snapshot object
    id_kind: str = 'integer'  # integer or UUID
    when_field: str = ''
    when_value: str | bool = ''
    public: bool = False
    ttl: int = 3600
    asset_lookup: str = ''     # fixed read-only POST names/locations
    auto: bool = True
    scope: str = ''            # additional scope, if different from the parent


# Child endpoints are read-only and use only IDs observed in parent data.
# A structure lookup also needs its separately disclosed read-only scope.
PILOT_DETAILS = {d.key: d for d in (
    # These two batch-lookup APIs are read-only POSTs. Fetch them on demand;
    # querying every stack individually would exhaust ESI's error budget.
    PilotDetail('asset_name', 'Пользовательское название', 'assets', 'assets/names', 'item_id', 'list', when_field='is_singleton', when_value=True, asset_lookup='names', auto=False),
    PilotDetail('asset_location', 'Координаты предмета', 'assets', 'assets/locations', 'item_id', 'list', asset_lookup='locations', auto=False),
    # location_id can also be a station or a parent item. Only the "other"
    # variant is offered, and ESI still decides whether it is an accessible
    # structure; we never enumerate or query an arbitrary browser-provided ID.
    PilotDetail('asset_structure', 'Структура размещения', 'assets', '/universe/structures/{id}', 'location_id', 'object',
                when_field='location_type', when_value='other', auto=False, scope='esi-universe.read_structures.v1'),
    # A current location explicitly identifying a structure may use the same
    # restricted read-only endpoint. Never enumerate IDs or query automatically.
    PilotDetail('location_structure', 'Узнать название структуры', 'location', '/universe/structures/{id}', 'structure_id', 'object',
                auto=False, scope='esi-universe.read_structures.v1'),
    # Only the fleet_id from the pilot's already-consented current fleet is
    # usable. ESI can additionally require an appropriate in-game fleet role.
    # Never enumerate fleet IDs or poll rapidly changing fleet membership.
    PilotDetail('fleet_info', 'Настройки флота', 'fleet', '/fleets/{id}', 'fleet_id', 'object', auto=False, ttl=60),
    PilotDetail('fleet_members', 'Участники флота', 'fleet', '/fleets/{id}/members', 'fleet_id', 'list', auto=False, ttl=60),
    PilotDetail('fleet_wings', 'Крылья и отряды', 'fleet', '/fleets/{id}/wings', 'fleet_id', 'list', auto=False, ttl=60),
    PilotDetail('contract_items', 'Предметы контракта', 'contracts', 'contracts/{id}/items', 'contract_id', 'list'),
    PilotDetail('contract_bids', 'Ставки аукциона', 'contracts', 'contracts/{id}/bids', 'contract_id', 'list', when_field='type', when_value='auction'),
    PilotDetail('calendar_event', 'Подробности события', 'calendar', 'calendar/{id}', 'event_id', 'object'),
    PilotDetail('calendar_attendees', 'Приглашённые', 'calendar', 'calendar/{id}/attendees', 'event_id', 'list'),
    PilotDetail('access_list', 'Состав списка доступа', 'access_lists', 'access-lists/{id}', 'id', 'object', array_field='access_lists'),
    PilotDetail('freelance_participation', 'Участие в задании', 'freelance', 'freelance-jobs/{id}/participation', 'id', 'object', array_field='freelance_jobs', id_kind='uuid'),
    PilotDetail('mercenary_operation', 'Подробности операции', 'mercenary_operations', 'mercenary-tactical-operations/{id}', 'id', 'object', array_field='operations', id_kind='uuid'),
    PilotDetail('mercenary_den', 'Подробности логова', 'mercenary_dens', 'structures/mercenary-dens/{id}', 'id', 'object', array_field='mercenary_dens'),
    PilotDetail('campaign_participation', 'Участие в цели', 'campaigns', 'military-campaigns/objectives/{id}', 'id', 'object', id_kind='uuid'),
    # Killmail itself is public, but the link/hash came from the private parent
    # and is only served to the same authorized category as that parent.
    PilotDetail('killmail', 'Подробности боя', 'killmails', '/killmails/{id}/{hash}', 'killmail_id', 'object', public=True, ttl=30 * 86400),
)}


def details_for_module(module: str, scopes: set[str]) -> list[dict]:
    return [{'key': d.key, 'label': d.label, 'id_field': d.id_field,
             'array_field': d.array_field, 'when_field': d.when_field,
             'when_value': d.when_value, 'available': not d.scope or d.scope in scopes}
            for d in PILOT_DETAILS.values() if d.module == module]


# Records in these ESI views age out. Archive each observed record indefinitely,
# instead of replacing history with the latest limited upstream window. ESI
# cannot provide records that have already aged out before the first connection.
HISTORY_IDENTITIES = {
    'journal': ('id',), 'transactions': ('transaction_id',), 'mail': ('mail_id',),
    'contracts': ('contract_id',), 'order_history': ('order_id',), 'industry': ('job_id',),
    'mining': ('date', 'solar_system_id', 'type_id'), 'notifications': ('notification_id',),
    'contact_notifications': ('notification_id',), 'killmails': ('killmail_id',),
    'calendar': ('event_id',), 'campaigns': ('id',), 'paragon': ('id',),
}
HISTORY_DATES = {
    'mail': ('timestamp',), 'contracts': ('date_issued',), 'order_history': ('issued',),
    'industry': ('start_date',), 'notifications': ('timestamp',),
    'contact_notifications': ('send_date',), 'calendar': ('event_date',),
    'campaigns': ('last_modified',), 'paragon': ('last_modified', 'created'),
}
PILOT_SCOPES = tuple(sorted({module.scope for module in PILOT_MODULES.values()} |
                            {detail.scope for detail in PILOT_DETAILS.values() if detail.scope}))
PILOT_PERMISSIONS = tuple(PILOT_CATEGORIES)


def disclosure() -> list[dict]:
    """Generate exactly the personal scopes and categories we request/use."""
    return [
        {'id': category, 'label': label, 'description': description,
         'scopes': sorted({m.scope for m in PILOT_MODULES.values() if m.category == category} |
                          {d.scope for d in PILOT_DETAILS.values() if d.scope and PILOT_MODULES[d.module].category == category}),
         'modules': ([m.label for m in PILOT_MODULES.values() if m.category == category] +
                     [d.label for d in PILOT_DETAILS.values() if d.scope and PILOT_MODULES[d.module].category == category])}
        for category, (label, description) in PILOT_CATEGORIES.items()
    ]
