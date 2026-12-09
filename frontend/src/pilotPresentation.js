// Presentation only. None of these helpers executes HTML or modifies ESI data.

// EVE permits formatting tags in corporation titles. Remove only known inert
// formatting syntax; unknown tags remain literal React text, not markup.
export function plainEveTitle(value) {
  if (typeof value !== 'string') return value
  return value.replace(/<\/?(?:b|i|u)>|<color=(?:0x[\da-f]{6,8}|#[\da-f]{6,8})>|<\/color>|<fontsize=\d{1,3}>|<\/fontsize>/gi, '')
}

// Some ESI ship names have historically arrived as a Python-style Unicode
// representation. Decode only a complete, valid u'...' / u"..." with an
// actual hex Unicode escape. Never evaluate code. Keep the original alongside
// the tentative display because a real name could itself resemble a literal.
export function shipNamePresentation(value) {
  if (typeof value !== 'string' || value.length > 10000) return { text: value, decoded: false }
  const match = /^u(['"])([\s\S]*)\1$/.exec(value)
  if (!match) return { text: value, decoded: false }
  const [, quote, source] = match
  const escapes = { '\\': '\\', "'": "'", '"': '"', a: '\x07', b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v' }
  let output = '', decodedHex = false
  for (let index = 0; index < source.length; index += 1) {
    const character = source[index]
    if (character === quote) return { text: value, decoded: false }
    if (character !== '\\') { output += character; continue }
    index += 1
    if (index >= source.length) return { text: value, decoded: false }
    const escape = source[index]
    if (Object.hasOwn(escapes, escape)) { output += escapes[escape]; continue }
    const digits = escape === 'x' ? 2 : escape === 'u' ? 4 : escape === 'U' ? 8 : 0
    const hex = source.slice(index + 1, index + 1 + digits)
    if (!digits || hex.length !== digits || !/^[\da-f]+$/i.test(hex)) return { text: value, decoded: false }
    const codepoint = Number.parseInt(hex, 16)
    if (codepoint > 0x10ffff || (codepoint >= 0xd800 && codepoint <= 0xdfff)) return { text: value, decoded: false }
    output += String.fromCodePoint(codepoint)
    index += digits
    decodedHex = true
  }
  return decodedHex ? { text: output, decoded: true } : { text: value, decoded: false }
}

// Exact, comparable UTC seconds plus an arbitrary-precision decimal fraction.
// Never assume a local timezone or treat RFC3339 -00:00 as a known offset.
export function historyDateKey(value) {
  if (typeof value !== 'string' || value.length > 128) return null
  const match = /^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?([Zz]|[+-]\d{2}:\d{2})$/.exec(value)
  if (!match) return null
  const [, ys, ms, ds, hs, mins, ss, fraction = '', zone] = match
  const [year, month, day, hour, minute, second] = [ys, ms, ds, hs, mins, ss].map(Number)
  if (year < 1 || month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || minute > 59 || second > 59 || zone === '-00:00') return null
  const date = new Date(0)
  date.setUTCFullYear(year, month - 1, day)
  date.setUTCHours(hour, minute, second, 0)
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) return null
  if (zone.toLowerCase() !== 'z') {
    const zoneHour = Number(zone.slice(1, 3)), zoneMinute = Number(zone.slice(4, 6))
    if (zoneHour > 23 || zoneMinute > 59) return null
    const delta = (zoneHour * 60 + zoneMinute) * 60000
    date.setTime(date.getTime() + (zone[0] === '+' ? -delta : delta))
  }
  if (date.getUTCFullYear() < 1 || date.getUTCFullYear() > 9999) return null
  return `${date.toISOString().slice(0, 19)}.${fraction.replace(/0+$/, '')}`
}

function historyRecordId(value) {
  if (typeof value === 'number') return Number.isSafeInteger(value) && value > 0 ? BigInt(value) : null
  if (typeof value !== 'string' || !/^[1-9]\d{0,18}$/.test(value)) return null
  const id = BigInt(value)
  return id < 2n ** 63n ? id : null
}

export function corporationTimeline(items) {
  if (!Array.isArray(items)) return []
  const rows = items.map((record, index) => ({ record, index, key: historyDateKey(record?.start_date), id: historyRecordId(record?.record_id) }))
  const ids = new Set(rows.filter(row => row.id !== null).map(row => row.id.toString()))
  const canonicalOrder = ids.size === rows.length && rows.every(row => row.id !== null)
  const frequencies = new Map()
  for (const row of rows) if (row.key !== null) frequencies.set(row.key, (frequencies.get(row.key) || 0) + 1)
  if (canonicalOrder) {
    // ESI describes record_id as incrementing, including when dates tie.
    // Gaps are normal; they do not imply consecutive IDs for one character.
    rows.sort((left, right) => left.id > right.id ? -1 : left.id < right.id ? 1 : 0)
  } else {
    // Invalid or duplicated IDs cannot establish canonical order. Use known
    // dates for display only, and retain ESI order for ties/unknown dates.
    rows.sort((left, right) => {
      if (left.key === right.key) return left.index - right.index
      if (left.key === null) return 1
      if (right.key === null) return -1
      return left.key < right.key ? 1 : -1
    })
  }
  // A missing date, duplicate ID or timestamp contradicting the canonical
  // order makes the transitions unreliable. ESI does not supply exit dates.
  const chronologyConsistent = canonicalOrder && rows.every((row, index) =>
    row.key !== null && (index === 0 || rows[index - 1].key >= row.key))
  return rows.map((row, index) => {
    const newer = rows[index - 1]
    const currentCorp = historyRecordId(row.record?.corporation_id)
    const newerCorp = historyRecordId(newer?.record?.corporation_id)
    const canEstimate = chronologyConsistent && newer && currentCorp !== null && newerCorp !== null && currentCorp !== newerCorp &&
      frequencies.get(row.key) === 1 && frequencies.get(newer.key) === 1
    return { record: row.record, joinedAt: row.key === null ? null : row.record.start_date,
      estimatedExitAt: canEstimate ? newer.record.start_date : null }
  })
}
