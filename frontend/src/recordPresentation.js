// Names are supplied by the server only for IDs in an authorized snapshot.
// Keep unknown IDs visible as IDs; never invent a name for unresolved data.
import { plainEveTitle } from './pilotPresentation.js'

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
export function recordTitle(item, index, names = {}, formatEveTitle = false) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) return `Запись ${index + 1}`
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
export function recordMeta(item, names = {}) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) return ''
  const parts = []
  if (typeof item.quantity === 'number') parts.push(`${new Intl.NumberFormat('ru-RU').format(item.quantity)} шт.`)
  if (item.amount !== undefined && Number.isFinite(Number(item.amount)))
    parts.push(`${new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 }).format(Number(item.amount))} ISK`)
  const place = (resolvableField('location_id', item) ? resolvedName('location_id', item.location_id, names) : '') || resolvedName('solar_system_id', item.solar_system_id, names)
  if (place) parts.push(place)
  const when = item.date || item.timestamp || item.date_issued || item.start_date
  if (typeof when === 'string') {
    const date = new Date(when)
    if (!Number.isNaN(date.getTime())) parts.push(new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' }).format(date))
  }
  return parts.join(' · ')
}
