import { SKILL_GROUPS, SKILL_TYPES } from './skilldata/skillCatalog.js'
import { resolvedName } from './recordPresentation.js'

const UNKNOWN = 'unknown'

export function skillLevel(value) {
  return Number.isInteger(value) && value >= 0 && value <= 5 ? value : null
}

export function queueTargetLevel(value) {
  const level = skillLevel(value)
  return level !== null && level > 0 ? level : null
}

function skillIdentifier(value) {
  if (typeof value === 'number') return Number.isSafeInteger(value) && value > 0 ? String(value) : ''
  return typeof value === 'string' && /^[1-9]\d{0,18}$/.test(value) ? value : ''
}

// Never treat a missing, invalid or ambiguous entry as level zero. Snapshots
// may be partial, stale or independently permissioned from the queue.
export function trainedLevels(items) {
  const levels = new Map()
  if (!Array.isArray(items)) return levels
  for (const item of items) {
    const id = skillIdentifier(item?.skill_id)
    if (!id) continue
    const level = skillLevel(item?.trained_skill_level)
    levels.set(id, levels.has(id) && levels.get(id) !== level ? null : level)
  }
  return levels
}

export function queuedSkillLevel(item, levels) {
  const id = skillIdentifier(item?.skill_id)
  return id && levels instanceof Map && levels.has(id) ? levels.get(id) : null
}

// Only targets actually observed in this page up to the current row are
// marked planned. A gap, another page or a missing skill snapshot proves
// nothing about intermediate levels.
export function queuedTargetsByRow(items) {
  const seen = new Map()
  return (Array.isArray(items) ? items : []).map(item => {
    const id = skillIdentifier(item?.skill_id), target = queueTargetLevel(item?.finished_level)
    if (!id) return target === null ? [] : [target]
    if (!seen.has(id)) seen.set(id, new Set())
    if (target !== null) seen.get(id).add(target)
    return [...seen.get(id)]
  })
}

export function levelSquareStates(trained, target = null, observedTargets = []) {
  const learned = skillLevel(trained), planned = new Set()
  for (const value of [...(Array.isArray(observedTargets) ? observedTargets : []), target]) {
    const level = queueTargetLevel(value)
    if (level !== null) planned.add(level)
  }
  return Array.from({ length: 5 }, (_, index) => learned !== null && index < learned ? 'filled'
    : planned.has(index + 1) ? 'planned' : 'empty')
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
