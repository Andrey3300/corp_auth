// Authorization applies to groups of modules, including the event feed and
// overview counters. Keep this mapping in step with backend MODULE_PERMISSIONS.
export const MODULE_PERMISSIONS = Object.freeze({
  members: 'members', contracts: 'contracts', citadels: 'structures', pos: 'structures',
  wallets: 'finance', journal: 'finance', transactions: 'finance',
})

export function initialWorkspace() {
  return { overview: null, events: null, datasets: {}, denied: [], blocked: false, error: '' }
}

// Only explicitly temporary failures may reuse what was already shown. Unknown
// errors fail closed rather than assuming they were a network interruption.
export function isTemporaryReadError(error) {
  const status = error?.status
  return status === 0 || status === 408 || status === 425 || status === 429 || (status >= 500 && status <= 599)
}

export function restrictWorkspace(snapshot, granted) {
  if (snapshot.blocked) return { ...snapshot, overview: null, events: null, datasets: {} }
  const allowed = new Set(granted.filter(permission => !snapshot.denied.includes(permission)))
  const allowedModule = module => allowed.has(MODULE_PERMISSIONS[module])
  const overview = snapshot.overview ? {
    ...snapshot.overview,
    counts: Object.fromEntries(Object.entries(snapshot.overview.counts).filter(([module]) => allowedModule(module))),
    states: snapshot.overview.states.filter(state => allowedModule(state.module)),
    permissions: snapshot.overview.permissions.filter(permission => allowed.has(permission)),
    linked_members: allowed.has('members') ? snapshot.overview.linked_members : null,
    wallet_total: allowed.has('finance') ? snapshot.overview.wallet_total : null,
  } : null
  return {
    ...snapshot,
    overview,
    events: snapshot.events?.filter(event => allowedModule(event.module)) ?? null,
    datasets: Object.fromEntries(Object.entries(snapshot.datasets).filter(([module]) => allowedModule(module))),
  }
}

// Called immediately on an explicit refusal, without waiting for unrelated GETs
// to finish. A whole-corporation refusal clears all previously displayed data.
export function revokeWorkspace(snapshot, granted, permissions = [], blockAll = false) {
  return restrictWorkspace({
    ...snapshot,
    denied: [...new Set([...snapshot.denied, ...permissions])],
    blocked: snapshot.blocked || blockAll,
    error: blockAll
      ? 'Доступ к корпорации не подтверждён. Данные скрыты.'
      : 'Доступ к части разделов не подтверждён. Эти данные скрыты.',
  }, granted)
}

// Reconcile as individual reads settle so a slow endpoint cannot block other
// saved data. Pending reads retain their prior values but cannot confirm a
// refused permission; confirmation requires the overview and every requested
// record endpoint in that group to succeed in the current round.
export function reconcileWorkspace(previous, granted, results) {
  const entries = [results.overview, results.events, ...Object.values(results.records)]
  const denied = new Set(previous.denied)
  const rejected = result => result.status === 'rejected'
  const fatal = result => rejected(result) && !isTemporaryReadError(result.reason)
  const overviewOk = results.overview.status === 'fulfilled'
  const eventsOk = results.events.status === 'fulfilled'
  const confirmed = overviewOk && eventsOk && results.overview.value.permissions.length > 0
  const blocked = fatal(results.overview) || fatal(results.events) ||
    (overviewOk && !results.overview.value.permissions.length) || (previous.blocked && !confirmed)

  for (const permission of granted) {
    const groupResults = Object.entries(results.records)
      .filter(([module]) => MODULE_PERMISSIONS[module] === permission).map(([, result]) => result)
    const absentFromOverview = overviewOk && !results.overview.value.permissions.includes(permission)
    if (absentFromOverview || groupResults.some(fatal)) denied.add(permission)
    else if (overviewOk && groupResults.length && groupResults.every(result => result.status === 'fulfilled')) denied.delete(permission)
  }

  const choose = (result, old, empty) => result.status === 'fulfilled' ? result.value
    : result.status === 'pending' || isTemporaryReadError(result.reason) ? old : empty
  const datasets = {}
  for (const [module, result] of Object.entries(results.records)) {
    const value = choose(result, previous.datasets[module], undefined)
    if (value !== undefined) datasets[module] = value
  }
  const temporary = entries.some(result => rejected(result) && isTemporaryReadError(result.reason))
  const deniedCurrently = granted.some(permission => denied.has(permission))
  const warnings = []
  if (blocked) warnings.push('Доступ к корпорации не подтверждён. Данные скрыты.')
  else if (deniedCurrently) warnings.push('Доступ к части разделов не подтверждён. Эти данные скрыты.')
  if (temporary) warnings.push('Не удалось обновить часть данных. Показаны последние полученные данные, если они есть; они могут быть устаревшими.')
  return restrictWorkspace({
    overview: choose(results.overview, previous.overview, null),
    events: choose(results.events, previous.events, null),
    datasets, denied: [...denied], blocked, error: warnings.join(' '),
  }, granted)
}
