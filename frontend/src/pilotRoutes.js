// Hash routes work when Windows serves the SPA from its single origin. A
// character ID is only a route parameter, never a permission check. Preserve
// int64 IDs as decimal strings rather than rounding them in JavaScript.
const MAX_ID = 9223372036854775807n
const MAX_SAFE = BigInt(Number.MAX_SAFE_INTEGER)

function canonicalId(id) {
  if (typeof id === 'number') {
    if (!Number.isSafeInteger(id) || id <= 0) return null
    return String(id)
  }
  if (typeof id !== 'string' || !/^[1-9]\d{0,18}$/.test(id)) return null
  return BigInt(id) <= MAX_ID ? id : null
}

export function pilotIdFromHash(hash) {
  const match = /^#pilot\/([1-9]\d{0,18})$/.exec(hash || '')
  if (!match) return null
  const id = canonicalId(match[1])
  if (!id) return null
  return BigInt(id) <= MAX_SAFE ? Number(id) : id
}

export function pilotHash(id) {
  const value = canonicalId(id)
  if (!value) throw new TypeError('Invalid character ID')
  return `#pilot/${value}`
}
