import test from 'node:test'
import assert from 'node:assert/strict'
import { corporationTimeline, historyDateKey, plainEveTitle, shipNamePresentation } from '../src/pilotPresentation.js'

test('only EVE title formatting is removed and arbitrary markup remains inert text', () => {
  assert.equal(plainEveTitle('<color=0xffffffff><b>Main</color>'), 'Main')
  assert.equal(plainEveTitle('<b>Tech III Group</b>'), 'Tech III Group')
  assert.equal(plainEveTitle('<script>alert(1)</script><b>Title</b>'), '<script>alert(1)</script>Title')
  assert.equal(plainEveTitle('I <3 ships'), 'I <3 ships')
  assert.equal(plainEveTitle(null), null)
})

test('Python-like unicode ship literals are decoded conservatively, without evaluation', () => {
  const source = String.raw`u'\u03A9 Sample Ship'`
  assert.deepEqual(shipNamePresentation(source), { text: 'Ω Sample Ship', decoded: true })
  assert.equal(source, String.raw`u'\u03A9 Sample Ship'`)
  assert.equal(shipNamePresentation(String.raw`u"\U0001f680\'s ship"`).text, "🚀's ship")
  assert.equal(shipNamePresentation(String.raw`u'\x41 BC'`).text, 'A BC')
  for (const value of [String.raw`u'ordinary name'`, String.raw`u'\\u30e0'`, String.raw`u'\u30zz'`,
    String.raw`u'\ud800'`, String.raw`u'\U00110000'`, String.raw`u'\u30e0\q'`,
    String.raw`u'\u30e0' + alert(1)`, 'normal ship']) {
    assert.deepEqual(shipNamePresentation(value), { text: value, decoded: false }, value)
  }
})

test('history comparison validates dates, offsets and arbitrary fractional precision', () => {
  assert.equal(historyDateKey('2023-01-01T02:00:00.100+02:00'), '2023-01-01T00:00:00.1')
  assert.ok(historyDateKey('2023-01-01T00:00:00.0000002Z') > historyDateKey('2023-01-01T00:00:00.0000001Z'))
  assert.equal(historyDateKey('2023-01-01T00:00:00.000Z'), historyDateKey('2023-01-01T00:00:00Z'))
  for (const bad of ['2023-02-29T00:00:00Z', '2024-04-31T00:00:00Z', '2024-01-01',
    '2024-01-01T00:00:00', '2024-01-01T00:00:00-00:00', '2024-01-01T00:00:60Z',
    '2024-01-01T00:00:00+24:00', 'garbage', null]) assert.equal(historyDateKey(bad), null)
  assert.notEqual(historyDateKey('2024-02-29T00:00:00Z'), null)
})

test('corporation exits are estimated only from an unambiguous later start', () => {
  const old = { record_id: 1, corporation_id: 10, start_date: '2020-01-01T00:00:00Z' }
  const mid = { record_id: 2, corporation_id: 20, start_date: '2022-01-01T00:00:00Z' }
  const newest = { record_id: 3, corporation_id: 30, start_date: '2023-01-01T00:00:00Z' }
  const result = corporationTimeline([mid, newest, old])
  assert.deepEqual(result.map(row => row.record.record_id), [3, 2, 1])
  assert.deepEqual(result.map(row => row.estimatedExitAt), [null, newest.start_date, mid.start_date])
  assert.equal(result[2].joinedAt, old.start_date)
  assert.deepEqual(corporationTimeline([newest]).map(row => row.estimatedExitAt), [null])
  assert.equal(corporationTimeline([old, { ...mid, corporation_id: 10 }])[1].estimatedExitAt, null)
})

test('tied or invalid starts do not manufacture exits', () => {
  const records = [
    { record_id: 1, corporation_id: 1, start_date: '2020-01-01T00:00:00Z' },
    { record_id: 2, corporation_id: 2, start_date: '2021-01-01T00:00:00Z' },
    { record_id: 3, corporation_id: 3, start_date: '2021-01-01T01:00:00+01:00' },
    { record_id: 4, corporation_id: 4, start_date: '2022-01-01T00:00:00Z' },
  ]
  assert.deepEqual(corporationTimeline(records).map(row => row.estimatedExitAt), [null, null, null, null])
  const invalid = corporationTimeline([records[0], records[3], { ...records[1], start_date: 'unknown' }])
  assert.ok(invalid.every(row => row.estimatedExitAt === null))
  assert.equal(invalid.find(row => row.record.record_id === 2).joinedAt, null)
  const contradiction = corporationTimeline([
    { record_id: '9007199254740995', corporation_id: 1, start_date: '2020-01-01T00:00:00Z' },
    { record_id: '9007199254740993', corporation_id: 2, start_date: '2021-01-01T00:00:00Z' },
  ])
  assert.ok(contradiction.every(row => row.estimatedExitAt === null))
  // A contradictory date must not override canonical record order.
  assert.deepEqual(contradiction.map(row => row.record.record_id), ['9007199254740995', '9007199254740993'])
  const monotonic = corporationTimeline([
    { record_id: '9007199254740993', corporation_id: 1, start_date: '2020-01-01T00:00:00Z' },
    { record_id: '9007199254740995', corporation_id: 2, start_date: '2021-01-01T00:00:00Z' },
  ])
  assert.equal(monotonic[1].estimatedExitAt, '2021-01-01T00:00:00Z')
})

test('history uses canonical IDs for equal dates and refuses uncertain transitions', () => {
  const old = { record_id: 2, corporation_id: 10, start_date: '2020-01-01T00:00:00Z' }
  const tie1 = { record_id: 40, corporation_id: 11, start_date: '2021-01-01T00:00:00Z' }
  const tie2 = { record_id: 90, corporation_id: 12, start_date: '2021-01-01T00:00:00Z' }
  const latest = { record_id: 200, corporation_id: 13, start_date: '2022-01-01T00:00:00Z' }
  const tied = corporationTimeline([tie1, old, latest, tie2])
  assert.deepEqual(tied.map(row => row.record.record_id), [200, 90, 40, 2])
  assert.ok(tied.every(row => row.estimatedExitAt === null))

  for (const badId of [undefined, null, 0, -1, true, 1.5, Number.MAX_SAFE_INTEGER + 1,
    '0', '01', '9223372036854775808', '99999999999999999999999999999999']) {
    const result = corporationTimeline([old, { ...latest, record_id: badId }])
    assert.ok(result.every(row => row.estimatedExitAt === null), String(badId))
  }
  const duplicate = corporationTimeline([old, { ...latest, record_id: 2 }])
  assert.ok(duplicate.every(row => row.estimatedExitAt === null))
  assert.deepEqual(duplicate.map(row => row.record.start_date), [latest.start_date, old.start_date])
  for (const badCorp of [undefined, null, 0, 'not an id']) {
    const result = corporationTimeline([old, { ...latest, corporation_id: badCorp }])
    assert.ok(result.every(row => row.estimatedExitAt === null), String(badCorp))
  }
  const missingDate = corporationTimeline([old, { ...tie1, start_date: 'bad' }, latest])
  assert.deepEqual(missingDate.map(row => row.record.record_id), [200, 40, 2])
  assert.ok(missingDate.every(row => row.estimatedExitAt === null))
})
