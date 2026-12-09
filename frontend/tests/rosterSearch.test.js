import test from 'node:test'
import assert from 'node:assert/strict'
import { rosterMatches } from '../src/rosterSearch.js'

test('search matches both ESI and site names for the same stored identity', () => {
  const member = { id: '9007199254741007', name: 'Old ESI Name', site_name: 'Renamed Test Pilot' }
  assert.equal(rosterMatches(member, ' OLD esi '), true)
  assert.equal(rosterMatches(member, 'nAmEd'), true)
  assert.equal(rosterMatches(member, '9007199254741007'), true)
  assert.equal(rosterMatches(member, 'something else'), false)
  assert.equal(rosterMatches(member, ''), true)
})

test('missing names and non-Latin text remain searchable without mutating roster', () => {
  const members = [{ id: 13, name: '', site_name: 'Пилот Ёлка' }, { id: 20, name: 'Другой' }]
  assert.deepEqual(members.filter(m => rosterMatches(m, 'ЁЛК')).map(m => m.id), [13])
  assert.deepEqual(members.filter(m => rosterMatches(m, '20')).map(m => m.id), [20])
  assert.equal(members.length, 2)
})
