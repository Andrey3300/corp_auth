// A missing or failed first load is unknown, not an empty ESI snapshot.
// After a later failure the last complete snapshot remains available, but may be stale.
export function completeSnapshot(state) {
  return Boolean(state?.last_success && state?.complete === true)
}

export function snapshotCount(state, count) {
  return completeSnapshot(state) && Number.isSafeInteger(count) && count >= 0 ? count : null
}

export function structureCounts(citadels, pos) {
  const count = dataset => snapshotCount(dataset?.state, Array.isArray(dataset?.items) ? dataset.items.length : null)
  const upwell = count(citadels)
  const starbases = count(pos)
  return { upwell, pos: starbases, total: upwell === null || starbases === null ? null : upwell + starbases }
}
