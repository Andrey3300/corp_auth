"""Opt-in corporate ESI read-only catalog; never accept paths from a browser.

Site permissions here are separate from basic roster and from pilot personal
categories. Source characters must also have the actual EVE roles required by
CCP. The schema was compared with a mirror for the pinned compatibility date;
real CCP behavior and role requirements still require live verification.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CorporateModule:
    key: str
    label: str
    category: str
    scope: str
    path: str  # fixed path with one {corp_id}; GET only
    kind: str = 'list'  # list, pages, object, scalar, cursor
    identity: str = ''
    history: bool = False
    date_field: str = ''
    array_field: str = ''
    ttl: int = 3600
    note: str = ''


EXTENDED_CATEGORIES = {
    'corp_personnel': ('Кадры и роли', 'Игровые роли, звания, сведения об участниках и их подключении.'),
    'corp_assets': ('Корпоративные активы', 'Активы, чертежи, дивизионы и журналы контейнеров.'),
    'corp_industry': ('Производство и добыча', 'Производственные работы, лунные извлечения и наблюдатели добычи.'),
    'corp_market': ('Корпоративный рынок', 'Ордера корпорации, их история и акционеры.'),
    'corp_diplomacy': ('Контакты и репутация', 'Корпоративные контакты, отношения, медали и фракционные войны.'),
    'corp_infrastructure': ('Инфраструктура', 'Объекты производства, таможни, Skyhooks и Sovereignty Hubs.'),
    'corp_activity': ('Проекты и бои', 'Корпоративные проекты, внештатные задания и последние бои.'),
}


EXTENDED_MODULES = {m.key: m for m in (
    CorporateModule('member_tracking', 'Учёт участников', 'corp_personnel', 'esi-corporations.track_members.v1', '/corporations/{corp_id}/membertracking', identity='character_id', note='Дата входа/выхода, корабль и база, если ESI их предоставляет; могут устаревать.'),
    CorporateModule('member_limit', 'Лимит участников', 'corp_personnel', 'esi-corporations.track_members.v1', '/corporations/{corp_id}/members/limit', 'scalar'),
    CorporateModule('member_roles', 'Игровые роли участников', 'corp_personnel', 'esi-corporations.read_corporation_membership.v1', '/corporations/{corp_id}/roles', identity='character_id'),
    CorporateModule('role_history', 'История игровых ролей', 'corp_personnel', 'esi-corporations.read_corporation_membership.v1', '/corporations/{corp_id}/roles/history', 'pages', note='Текущий снимок ограниченного ESI окна; одинаковые события не имеют уникального ID, поэтому отдельный архив не обещается.'),
    CorporateModule('member_titles', 'Звания участников', 'corp_personnel', 'esi-corporations.read_titles.v1', '/corporations/{corp_id}/members/titles', identity='character_id'),
    CorporateModule('titles', 'Корпоративные звания', 'corp_personnel', 'esi-corporations.read_titles.v1', '/corporations/{corp_id}/titles'),
    CorporateModule('assets', 'Корпоративные активы', 'corp_assets', 'esi-assets.read_corporation_assets.v1', '/corporations/{corp_id}/assets', 'pages', identity='item_id', note='Только последний полный снимок; названия типов и мест могут оставаться ID.'),
    CorporateModule('blueprints', 'Корпоративные чертежи', 'corp_assets', 'esi-corporations.read_blueprints.v1', '/corporations/{corp_id}/blueprints', 'pages', identity='item_id'),
    CorporateModule('divisions', 'Дивизионы', 'corp_assets', 'esi-corporations.read_divisions.v1', '/corporations/{corp_id}/divisions', 'object'),
    CorporateModule('container_logs', 'Журнал контейнеров', 'corp_assets', 'esi-corporations.read_container_logs.v1', '/corporations/{corp_id}/containers/logs', 'pages', note='Снимок доступных записей ESI за семь дней; отдельные одинаковые действия не имеют стабильного ID.'),
    CorporateModule('industry_jobs', 'Производственные работы', 'corp_industry', 'esi-industry.read_corporation_jobs.v1', '/corporations/{corp_id}/industry/jobs', 'pages', identity='job_id', history=True, date_field='start_date', note='Включены завершённые работы в доступном окне ESI; архивируются наблюдённые записи.'),
    CorporateModule('mining_extractions', 'Лунные извлечения', 'corp_industry', 'esi-industry.read_corporation_mining.v1', '/corporation/{corp_id}/mining/extractions', 'pages'),
    CorporateModule('mining_observers', 'Наблюдатели добычи', 'corp_industry', 'esi-industry.read_corporation_mining.v1', '/corporation/{corp_id}/mining/observers', 'pages', identity='observer_id', note='Список наблюдателей; подробный журнал каждого наблюдателя пока не загружается.'),
    CorporateModule('orders', 'Активные ордера', 'corp_market', 'esi-markets.read_corporation_orders.v1', '/corporations/{corp_id}/orders', 'pages', identity='order_id'),
    CorporateModule('order_history', 'История ордеров', 'corp_market', 'esi-markets.read_corporation_orders.v1', '/corporations/{corp_id}/orders/history', 'pages', identity='order_id', history=True, date_field='issued', note='ESI ограничивает историю; сохраняются наблюдённые записи.'),
    CorporateModule('shareholders', 'Акционеры', 'corp_market', 'esi-wallet.read_corporation_wallets.v1', '/corporations/{corp_id}/shareholders', 'pages'),
    CorporateModule('contacts', 'Корпоративные контакты', 'corp_diplomacy', 'esi-corporations.read_contacts.v1', '/corporations/{corp_id}/contacts', 'pages', identity='contact_id'),
    CorporateModule('contact_labels', 'Метки контактов', 'corp_diplomacy', 'esi-corporations.read_contacts.v1', '/corporations/{corp_id}/contacts/labels', identity='label_id'),
    CorporateModule('standings', 'Отношения', 'corp_diplomacy', 'esi-corporations.read_standings.v1', '/corporations/{corp_id}/standings', 'pages'),
    CorporateModule('medals', 'Медали', 'corp_diplomacy', 'esi-corporations.read_medals.v1', '/corporations/{corp_id}/medals', 'pages', identity='medal_id'),
    CorporateModule('medals_issued', 'Выданные медали', 'corp_diplomacy', 'esi-corporations.read_medals.v1', '/corporations/{corp_id}/medals/issued', 'pages'),
    CorporateModule('fw_stats', 'Фракционные войны', 'corp_diplomacy', 'esi-corporations.read_fw_stats.v1', '/corporations/{corp_id}/fw/stats', 'object'),
    CorporateModule('facilities', 'Производственные объекты', 'corp_infrastructure', 'esi-corporations.read_facilities.v1', '/corporations/{corp_id}/facilities', identity='facility_id'),
    CorporateModule('customs_offices', 'Таможни', 'corp_infrastructure', 'esi-planets.read_customs_offices.v1', '/corporations/{corp_id}/customs_offices', 'pages', identity='office_id'),
    CorporateModule('skyhooks', 'Skyhooks', 'corp_infrastructure', 'esi-structures.read_corporation.v1', '/corporations/{corp_id}/structures/skyhooks', 'object', note='Общий список; подробности отдельных структур пока не загружаются.'),
    CorporateModule('sovereignty_hubs', 'Sovereignty Hubs', 'corp_infrastructure', 'esi-structures.read_corporation.v1', '/corporations/{corp_id}/structures/sovereignty-hubs', 'object', note='Общий список; подробности отдельных структур пока не загружаются.'),
    CorporateModule('killmails', 'Последние корпоративные бои', 'corp_activity', 'esi-killmails.read_corporation_killmails.v1', '/corporations/{corp_id}/killmails/recent', 'pages', identity='killmail_id', history=True, note='Архивируются ссылки ESI на наблюдённые бои; полные подробности пока не загружаются.'),
    CorporateModule('projects', 'Корпоративные проекты', 'corp_activity', 'esi-corporations.read_projects.v1', '/corporations/{corp_id}/projects', 'cursor', identity='id', history=True, date_field='last_modified', array_field='projects', note='Все доступные состояния; старые страницы и обновления загружаются постепенно.'),
    CorporateModule('freelance_jobs', 'Внештатные задания', 'corp_activity', 'esi-corporations.read_freelance_jobs.v1', '/corporations/{corp_id}/freelance-jobs', 'cursor', identity='id', history=True, date_field='last_modified', array_field='freelance_jobs', note='Доступные страницы загружаются постепенно; участники и детали пока не загружаются.'),
)}

# Required top-level ESI fields (or item fields for arrays) from the pinned
# compatibility schema. This checks structure and primitive types, not all
# nested constraints; never treat malformed arrays as a complete snapshot.
REQUIRED_FIELDS = {
    'member_tracking': (
        ('character_id', int),
    ),
    'member_limit': (
    ),
    'member_roles': (
        ('character_id', int),
    ),
    'role_history': (
        ('character_id', int),
        ('changed_at', str),
        ('issuer_id', int),
        ('role_type', str),
        ('old_roles', list),
        ('new_roles', list),
    ),
    'member_titles': (
        ('character_id', int),
        ('titles', list),
    ),
    'titles': (
    ),
    'assets': (
        ('type_id', int),
        ('quantity', int),
        ('location_id', int),
        ('location_type', str),
        ('item_id', int),
        ('location_flag', str),
        ('is_singleton', bool),
    ),
    'blueprints': (
        ('item_id', int),
        ('type_id', int),
        ('location_id', int),
        ('location_flag', str),
        ('quantity', int),
        ('time_efficiency', int),
        ('material_efficiency', int),
        ('runs', int),
    ),
    'divisions': (
    ),
    'container_logs': (
        ('logged_at', str),
        ('container_id', int),
        ('container_type_id', int),
        ('character_id', int),
        ('location_id', int),
        ('action', str),
        ('location_flag', str),
    ),
    'industry_jobs': (
        ('job_id', int),
        ('installer_id', int),
        ('facility_id', int),
        ('location_id', int),
        ('activity_id', int),
        ('blueprint_id', int),
        ('blueprint_type_id', int),
        ('blueprint_location_id', int),
        ('output_location_id', int),
        ('runs', int),
        ('status', str),
        ('duration', int),
        ('start_date', str),
        ('end_date', str),
    ),
    'mining_extractions': (
        ('structure_id', int),
        ('moon_id', int),
        ('extraction_start_time', str),
        ('chunk_arrival_time', str),
        ('natural_decay_time', str),
    ),
    'mining_observers': (
        ('last_updated', str),
        ('observer_id', int),
        ('observer_type', str),
    ),
    'orders': (
        ('duration', int),
        ('wallet_division', int),
        ('order_id', int),
        ('type_id', int),
        ('region_id', int),
        ('location_id', int),
        ('range', str),
        ('price', (int, float)),
        ('volume_total', int),
        ('volume_remain', int),
        ('issued', str),
        ('issued_by', int),
    ),
    'order_history': (
        ('wallet_division', int),
        ('duration', int),
        ('state', str),
        ('order_id', int),
        ('type_id', int),
        ('region_id', int),
        ('location_id', int),
        ('range', str),
        ('price', (int, float)),
        ('volume_total', int),
        ('volume_remain', int),
        ('issued', str),
    ),
    'shareholders': (
        ('shareholder_id', int),
        ('shareholder_type', str),
        ('share_count', int),
    ),
    'contacts': (
        ('standing', (int, float)),
        ('contact_type', str),
        ('contact_id', int),
    ),
    'contact_labels': (
        ('label_id', int),
        ('label_name', str),
    ),
    'standings': (
        ('from_id', int),
        ('from_type', str),
        ('standing', (int, float)),
    ),
    'medals': (
        ('medal_id', int),
        ('title', str),
        ('description', str),
        ('creator_id', int),
        ('created_at', str),
    ),
    'medals_issued': (
        ('medal_id', int),
        ('character_id', int),
        ('reason', str),
        ('status', str),
        ('issuer_id', int),
        ('issued_at', str),
    ),
    'fw_stats': (
        ('kills', dict),
        ('victory_points', dict),
    ),
    'facilities': (
        ('facility_id', int),
        ('type_id', int),
        ('system_id', int),
    ),
    'customs_offices': (
        ('office_id', int),
        ('system_id', int),
        ('reinforce_exit_start', int),
        ('reinforce_exit_end', int),
        ('allow_alliance_access', bool),
        ('allow_access_with_standings', bool),
    ),
    'skyhooks': (
        ('skyhooks', list),
    ),
    'sovereignty_hubs': (
        ('sovereignty_hubs', list),
    ),
    'killmails': (
        ('killmail_id', int),
        ('killmail_hash', str),
    ),
    'projects': (
        ('id', str),
        ('name', str),
        ('state', str),
        ('last_modified', str),
        ('progress', dict),
    ),
    'freelance_jobs': (
        ('id', str),
        ('name', str),
        ('state', str),
        ('last_modified', str),
        ('progress', dict),
    ),
}

EXTENDED_SCOPES = tuple(sorted({module.scope for module in EXTENDED_MODULES.values()}))
EXTENDED_PERMISSIONS = tuple(EXTENDED_CATEGORIES)


def disclosure() -> list[dict]:
    return [{'id': key, 'label': label, 'description': description,
             'scopes': sorted({m.scope for m in EXTENDED_MODULES.values() if m.category == key}),
             'modules': [m.label for m in EXTENDED_MODULES.values() if m.category == key]}
            for key, (label, description) in EXTENDED_CATEGORIES.items()]
