import { SKILL_GROUPS, SKILL_TYPES } from './skilldata/skillCatalog.js'
import { resolvedName } from './recordPresentation.js'

const UNKNOWN = 'unknown'

export function skillLevel(value) {
  return Number.isInteger(value) && value >= 0 && value <= 5 ? value : null
}

export function skillName(item, names = {}) {
  const id = item?.skill_id
  const known = SKILL_TYPES[String(id)]
  return resolvedName('skill_id', id, names) || known?.[1] ||
    (typeof id === 'number' || typeof id === 'string' ? `Навык #${id}` : 'Неизвестный навык')
}

export function groupSkills(items, names = {}) {
  const groups = new Map()
  for (const [index, item] of (Array.isArray(items) ? items : []).entries()) {
    const known = SKILL_TYPES[String(item?.skill_id)]
    const id = known && SKILL_GROUPS[String(known[0])] ? String(known[0]) : UNKNOWN
    if (!groups.has(id)) groups.set(id, { id, name: id === UNKNOWN ? 'Неизвестная группа' : SKILL_GROUPS[id], items: [] })
    groups.get(id).items.push({ item, index, name: skillName(item, names) })
  }
  const result = [...groups.values()]
  for (const group of result) group.items.sort((a, b) => a.name.localeCompare(b.name, 'ru') || a.index - b.index)
  result.sort((a, b) => a.id === UNKNOWN ? (b.id === UNKNOWN ? 0 : 1)
    : b.id === UNKNOWN ? -1 : a.name.localeCompare(b.name, 'ru'))
  return result
}
