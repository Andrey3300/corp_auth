// Names are supplied by the server only for IDs in an authorized snapshot.
// Keep unknown IDs visible as IDs; never invent a name for unresolved data.
import { plainEveTitle } from './pilotPresentation.js'
import { formatMoney } from './moneyPresentation.js'
import { SKINR_COMPONENT_NAMES } from './pilotdata/skinrCatalog.js'

const NAME_FIELDS = new Set([
  'type_id', 'skill_id', 'ship_type_id', 'product_type_id', 'blueprint_type_id',
  'implant_type_id', 'system_id', 'solar_system_id', 'station_id', 'region_id',
  'constellation_id', 'faction_id', 'corporation_id', 'alliance_id', 'character_id',
  'client_id', 'first_party_id', 'second_party_id', 'issuer_id', 'assignee_id',
  'acceptor_id', 'contact_id', 'recipient_id', 'from', 'location_id',
])
const TYPES = {
  daily_goal_payouts: 'Награда за ежедневное задание',
  player_donation: 'Перевод игрока',
  market_transaction: 'Рыночная операция',
  bounty: 'Bounty', bounty_prize: 'Bounty-награда',
  bounty_prizes: 'Награда за уничтожение',
  bounty_prize_corporation_tax: 'Налог с bounty',
  bounty_reimbursement: 'Возмещение bounty', bounty_surcharge: 'Сбор bounty',
  npc_bounty_security_tax: 'Налог с наград NPC',
  corporation_payment: 'Операция corporation_payment',
  corporation_account_deposit: 'Взнос в кошелёк корпорации',
  corporation_account_withdrawal: 'Вывод из кошелька корпорации',
}
const STANDING_TYPES = { faction: 'Фракция', npc_corp: 'Корпорация NPC', agent: 'Агент' }
const COMPONENT_TYPES = { nanocoating: 'Нанопокрытие', pattern: 'Узор', metallic: 'Металлик' }
const countFormat = new Intl.NumberFormat('ru-RU')

export function resolvedName(field, value, names = {}) {
  if (!NAME_FIELDS.has(field) || (typeof value !== 'number' && typeof value !== 'string')) return ''
  return typeof names[`${field}:${value}`] === 'string' ? names[`${field}:${value}`] : ''
}
// Some fields share an ID slot with non-public or incompatible entity types.
// Only resolve them when their enclosing record identifies a supported type.
export function resolvableField(field, record) {
  if (field === 'location_id') return ['station', 'solar_system'].includes(record?.location_type)
  if (field === 'recipient_id') return ['character', 'corporation', 'alliance'].includes(record?.recipient_type)
  return true
}
export function readableType(value) {
  if (typeof value !== 'string') return ''
  return TYPES[value] || value.replaceAll('_', ' ')
}
function text(value) {
  return typeof value === 'string' && value.trim() && value.trim() !== '-' ? value.trim() : ''
}
function identifier(value) {
  if (typeof value === 'number') return Number.isSafeInteger(value) && value > 0 ? String(value) : ''
  return typeof value === 'string' && /^[1-9]\d{0,18}$/.test(value) ? value : ''
}
function catalogName(catalog, value) {
  const id = identifier(value)
  return id && catalog && Object.hasOwn(catalog, id) && typeof catalog[id] === 'string' ? catalog[id] : ''
}
export function skinrName(value) {
  return catalogName(SKINR_COMPONENT_NAMES, value)
}
export function skinrType(value) {
  if (typeof value !== 'string' || !value) return 'Тип не указан'
  return COMPONENT_TYPES[value] || `Тип: ${value}`
}
export function skinrRuns(runs) {
  if (!runs || typeof runs !== 'object' || Array.isArray(runs)) return 'не указаны'
  const remaining = Number.isSafeInteger(runs.remaining) && runs.remaining >= 0 ? runs.remaining : null
  if (runs.unlimited === true) return remaining === null ? 'не ограничены' : `не ограничены; остаток по ESI: ${countFormat.format(remaining)}`
  return remaining === null ? 'не указаны' : countFormat.format(remaining)
}
export function blueprintQuantity(value) {
  if (value === -1) return '1 оригинал'
  if (value === -2) return '1 копия'
  if (Number.isSafeInteger(value) && value > 0) return `${countFormat.format(value)} шт. (стопка)`
  return Number.isSafeInteger(value) ? `Неизвестный код ESI: ${value}` : 'Не указано'
}
export function blueprintRuns(item) {
  const runs = item?.runs
  if (runs === -1) {
    if (item?.quantity === -1) return 'Не ограничены'
    if (item?.quantity === -2) return 'Неизвестно (противоречивый код ESI -1)'
    // Stacks may also contain ancient relics; -1 alone is not proof of an
    // indefinitely usable original when the quantity/type is ambiguous.
    return 'Неизвестно (код ESI -1)'
  }
  if (Number.isSafeInteger(runs) && runs >= 0) return item?.quantity === -1
    ? `${countFormat.format(runs)} (по ESI; противоречит коду оригинала)` : countFormat.format(runs)
  return Number.isSafeInteger(runs) ? `Неизвестный код ESI: ${runs}` : 'Не указаны'
}
export function standingType(value) {
  return Object.hasOwn(STANDING_TYPES, value) ? STANDING_TYPES[value] : 'Неизвестный тип'
}
export function standingName(item, catalog = {}) {
  const kind = item?.from_type
  return typeof kind === 'string' && Object.hasOwn(STANDING_TYPES, kind) ? catalogName(catalog?.[kind], item?.from_id) : ''
}
export function standingTitle(item, catalog = {}) {
  const id = identifier(item?.from_id)
  return standingName(item, catalog) || (id ? `${standingType(item?.from_type)} #${id}` : 'Неизвестный источник отношения')
}
export function standingValue(value) {
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : 'не указано'
}
function contractParty(item, field, label, names) {
  const id = identifier(item?.[field])
  return id ? resolvedName(field, item[field], names) || `${label} #${id}` : `${label}: не указан`
}
export function recordTitle(item, index, names = {}, formatEveTitle = false, kind = '', catalog = {}) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) return `Запись ${index + 1}`
  if (kind === 'contracts') return `${contractParty(item, 'issuer_id', 'Издатель', names)} - ${contractParty(item, 'assignee_id', 'Получатель', names)}`
  if (kind === 'standings') return standingTitle(item, catalog)
  if (kind === 'skinr_components') {
    const id = identifier(item.component_id)
    return skinrName(item.component_id) || (id ? `Неизвестный компонент SKINR #${id}` : 'Неизвестный компонент SKINR')
  }
  const typeField = ['type_id', 'skill_id', 'ship_type_id', 'product_type_id', 'implant_type_id', 'blueprint_type_id']
    .find(field => item[field] !== undefined && item[field] !== null)
  const typeName = typeField && (text(item.type_name) || resolvedName(typeField, item[typeField], names))
  const entities = [
    ['contact_id', 'Контакт'], ['character_id', 'Персонаж'], ['corporation_id', 'Корпорация'],
    ['alliance_id', 'Альянс'], ['faction_id', 'Фракция'], ['client_id', 'Контрагент'],
    ['first_party_id', 'Участник'], ['second_party_id', 'Участник'], ['issuer_id', 'Издатель'],
    ['assignee_id', 'Получатель'], ['acceptor_id', 'Участник'], ['recipient_id', 'Получатель'],
    ['from', 'Отправитель'], ['solar_system_id', 'Система'], ['system_id', 'Система'],
    ['station_id', 'Станция'], ['region_id', 'Регион'], ['constellation_id', 'Созвездие'],
  ]
  const entity = entities.find(([field]) => item[field] !== undefined && item[field] !== null)
  const entityName = entity && resolvableField(entity[0], item) && resolvedName(entity[0], item[entity[0]], names)
  const displayTitle = value => formatEveTitle ? plainEveTitle(value) : value
  return text(item.subject) || text(displayTitle(item.title)) || text(displayTitle(item.name)) || typeName || text(item.corporation_name) ||
    text(item.description) || readableType(item.ref_type) || text(item.note) ||
    (typeField ? `Тип #${item[typeField]}` : entityName || (entity ? `${entity[1]} #${item[entity[0]]}` : `Запись ${index + 1}`))
}
export function recordMeta(item, names = {}, kind = '') {
  if (!item || typeof item !== 'object' || Array.isArray(item)) return ''
  if (kind === 'standings') return `${standingType(item.from_type)} · Отношение в снимке: ${standingValue(item.standing)}`
  if (kind === 'skinr_components') return `${skinrType(item.type)} · Циклы: ${skinrRuns(item.runs)}`
  const parts = []
  if (kind === 'blueprints') {
    parts.push(blueprintQuantity(item.quantity), `Циклы: ${blueprintRuns(item)}`)
  } else if (typeof item.quantity === 'number') parts.push(`${countFormat.format(item.quantity)} шт.`)
  const amount = formatMoney(item.amount)
  if (amount !== '—') parts.push(`${amount} ISK`)
  if (kind === 'contracts' && text(item.title)) parts.push(text(item.title))
  const place = (resolvableField('location_id', item) ? resolvedName('location_id', item.location_id, names) : '') || resolvedName('solar_system_id', item.solar_system_id, names)
  if (place) parts.push(place)
  const when = item.date || item.timestamp || item.date_issued || item.start_date
  if (typeof when === 'string') {
    const date = new Date(when)
    if (!Number.isNaN(date.getTime())) parts.push(new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' }).format(date))
  }
  return parts.join(' · ')
}
