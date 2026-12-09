import test from 'node:test'
import assert from 'node:assert/strict'
import { initialWorkspace, isTemporaryReadError, reconcileWorkspace, restrictWorkspace, revokeWorkspace } from '../src/workspaceData.js'

const granted = ['members', 'contracts', 'structures']
const ok = value => ({ status: 'fulfilled', value })
const fail = status => ({ status: 'rejected', reason: { status } })
const overview = (permissions = granted, suffix = 'old') => ({
  permissions, counts: { members: 1, contracts: 1, citadels: 1, pos: 1 },
  states: [{ module: 'members' }, { module: 'contracts' }, { module: 'citadels' }, { module: 'pos' }],
  linked_members: 1, wallet_total: null, sources: [], marker: suffix,
})
const data = id => ({ items: [{ id }] })
const old = () => ({
  ...initialWorkspace(), overview: overview(),
  events: [{ id: 1, module: 'members' }, { id: 2, module: 'contracts' }],
  datasets: { members: data('old member'), contracts: data('old contract'), citadels: data('old citadel'), pos: data('old pos') },
})
const results = overrides => ({
  overview: ok(overview(granted, 'new')),
  events: ok([{ id: 3, module: 'members' }, { id: 4, module: 'contracts' }]),
  records: { members: ok(data('new member')), contracts: ok(data('new contract')), citadels: ok(data('new citadel')), pos: ok(data('new pos')) },
  ...overrides,
})

test('only explicitly temporary errors keep a previous response', () => {
  for (const status of [0, 408, 429, 500, 502, 503, 599]) assert.equal(isTemporaryReadError({ status }), true)
  for (const status of [undefined, 400, 401, 403, 404, 600]) assert.equal(isTemporaryReadError({ status }), false)
})

test('a partial network failure keeps just the old affected resources and warns', () => {
  const batch = results({ overview: fail(503), events: fail(0) })
  batch.records.contracts = fail(502)
  const next = reconcileWorkspace(old(), granted, batch)
  assert.equal(next.overview.marker, 'old')
  assert.equal(next.events[1].id, 2)
  assert.equal(next.datasets.contracts.items[0].id, 'old contract')
  assert.equal(next.datasets.members.items[0].id, 'new member')
  assert.match(next.error, /последние полученные данные.*устаревшими/i)
  assert.equal(next.blocked, false)

  // An empty successful response really is empty; it must replace old data.
  const empty = results({ events: ok([]) })
  empty.records.contracts = ok({ items: [] })
  const recovered = reconcileWorkspace(next, granted, empty)
  assert.deepEqual(recovered.events, [])
  assert.deepEqual(recovered.datasets.contracts.items, [])
  assert.equal(recovered.error, '')
})

test('an initial temporary failure remains unknown rather than an empty successful result', () => {
  const batch = results({ events: fail(503) })
  batch.records.contracts = fail(0)
  const next = reconcileWorkspace(initialWorkspace(), granted, batch)
  assert.equal(next.events, null)
  assert.equal(next.datasets.contracts, undefined)
  assert.equal(next.datasets.members.items[0].id, 'new member')
  assert.match(next.error, /не удалось обновить/i)
})

test('a refused module is hidden immediately in records, overview and events', () => {
  const before = old()
  const revoked = revokeWorkspace(before, granted, ['contracts'])
  assert.equal(revoked.datasets.contracts, undefined)
  assert.equal(revoked.overview.counts.contracts, undefined)
  assert.deepEqual(revoked.overview.states.map(s => s.module), ['members', 'citadels', 'pos'])
  assert.deepEqual(revoked.events.map(e => e.module), ['members'])
  assert.equal(revoked.datasets.members.items[0].id, 'old member')
  assert.match(revoked.error, /данные скрыты/i)

  const batch = results()
  batch.records.contracts = fail(403)
  const denied = reconcileWorkspace(revoked, granted, batch)
  assert.equal(denied.datasets.contracts, undefined)
  assert.deepEqual(denied.events.map(e => e.module), ['members'])
  assert(denied.denied.includes('contracts'))

  // A later successful module response without a confirmed overview is not enough.
  const noOverview = results({ overview: fail(503) })
  const stillDenied = reconcileWorkspace(denied, granted, noOverview)
  assert.equal(stillDenied.datasets.contracts, undefined)
  assert(stillDenied.denied.includes('contracts'))
  const restored = reconcileWorkspace(stillDenied, granted, results())
  assert.equal(restored.datasets.contracts.items[0].id, 'new contract')
  assert(!restored.denied.includes('contracts'))
})

test('grouped permissions require both Upwell and POS to confirm access', () => {
  const revoked = revokeWorkspace(old(), granted, ['structures'])
  assert.equal(revoked.datasets.citadels, undefined)
  assert.equal(revoked.datasets.pos, undefined)
  const batch = results()
  batch.records.pos = fail(503)
  const stillDenied = reconcileWorkspace(revoked, granted, batch)
  assert(stillDenied.denied.includes('structures'))
  assert.equal(stillDenied.datasets.citadels, undefined)
  assert.equal(stillDenied.datasets.pos, undefined)
  const restored = reconcileWorkspace(stillDenied, granted, results())
  assert.equal(restored.datasets.citadels.items[0].id, 'new citadel')
  assert.equal(restored.datasets.pos.items[0].id, 'new pos')
})

test('overview permission revocation wins over old events and stale corp list', () => {
  const batch = results({ overview: ok(overview(['members', 'structures'])), events: fail(503) })
  const next = reconcileWorkspace(old(), granted, batch)
  assert.equal(next.datasets.contracts, undefined)
  assert.equal(next.overview.counts.contracts, undefined)
  assert.deepEqual(next.events.map(e => e.module), ['members'])
  assert(next.denied.includes('contracts'))

  // A parent permission update is filtered at render time, without waiting for a GET.
  const limited = restrictWorkspace(old(), ['members'])
  assert.deepEqual(Object.keys(limited.datasets), ['members'])
  assert.deepEqual(limited.events.map(e => e.module), ['members'])
  assert.equal(limited.overview.counts.contracts, undefined)
})

test('corporation refusal clears all data until both common endpoints succeed', () => {
  const blocked = revokeWorkspace(old(), granted, [], true)
  assert.equal(blocked.overview, null)
  assert.deepEqual(blocked.datasets, {})
  assert.equal(blocked.events, null)

  const noEvents = reconcileWorkspace(blocked, granted, results({ events: fail(503) }))
  assert.equal(noEvents.blocked, true)
  assert.equal(noEvents.overview, null)
  assert.deepEqual(noEvents.datasets, {})

  const stillBlocked = reconcileWorkspace(blocked, granted, results({ overview: fail(403) }))
  assert.equal(stillBlocked.blocked, true)
  assert.deepEqual(stillBlocked.datasets, {})
  const restored = reconcileWorkspace(blocked, granted, results())
  assert.equal(restored.blocked, false)
  assert.equal(restored.overview.marker, 'new')
  assert.equal(restored.datasets.members.items[0].id, 'new member')
})

test('a fast saved module is shown while unrelated reads are pending', () => {
  const pending = { status: 'pending' }
  const batch = {
    overview: pending, events: pending,
    records: { members: ok(data('fast member')), contracts: pending, citadels: pending, pos: pending },
  }
  const first = reconcileWorkspace(initialWorkspace(), granted, batch)
  assert.equal(first.datasets.members.items[0].id, 'fast member')
  assert.equal(first.overview, null)
  assert.equal(first.datasets.contracts, undefined)

  // In a refresh, pending reads keep their old values until they settle.
  const refresh = reconcileWorkspace(old(), granted, batch)
  assert.equal(refresh.datasets.members.items[0].id, 'fast member')
  assert.equal(refresh.datasets.contracts.items[0].id, 'old contract')
  assert.equal(refresh.overview.marker, 'old')
  assert.equal(refresh.error, '')
  batch.records.contracts = fail(503)
  const timedOut = reconcileWorkspace(refresh, granted, batch)
  assert.equal(timedOut.datasets.contracts.items[0].id, 'old contract')
  assert.match(timedOut.error, /могут быть устаревшими/i)
})

test('pending reads never undo an explicit group or corporation refusal', () => {
  const pending = { status: 'pending' }
  const refused = revokeWorkspace(old(), granted, ['structures'])
  const batch = {
    overview: ok(overview()), events: pending,
    records: { members: ok(data('new member')), contracts: pending, citadels: ok(data('new citadel')), pos: pending },
  }
  const waiting = reconcileWorkspace(refused, granted, batch)
  assert(waiting.denied.includes('structures'))
  assert.equal(waiting.datasets.citadels, undefined)
  assert.equal(waiting.datasets.pos, undefined)
  batch.records.pos = ok(data('new pos'))
  const confirmed = reconcileWorkspace(waiting, granted, batch)
  assert(!confirmed.denied.includes('structures'))
  assert.equal(confirmed.datasets.citadels.items[0].id, 'new citadel')
  assert.equal(confirmed.datasets.pos.items[0].id, 'new pos')

  const blocked = revokeWorkspace(old(), granted, [], true)
  const stillBlocked = reconcileWorkspace(blocked, granted, batch)
  assert(stillBlocked.blocked)
  assert.deepEqual(stillBlocked.datasets, {})
  batch.events = ok([])
  const unblocked = reconcileWorkspace(stillBlocked, granted, batch)
  assert(!unblocked.blocked)
  assert.equal(unblocked.datasets.members.items[0].id, 'new member')
})
