import test from 'node:test'
import assert from 'node:assert/strict'
import { pilotHash, pilotIdFromHash } from '../src/pilotRoutes.js'

test('pilot routes are stable direct links and preserve int64 IDs', () => {
  assert.equal(pilotHash(2112948995), '#pilot/2112948995')
  assert.equal(pilotIdFromHash('#pilot/2112948995'), 2112948995)
  assert.equal(pilotHash('9007199254740993'), '#pilot/9007199254740993')
  assert.equal(pilotIdFromHash('#pilot/9007199254740993'), '9007199254740993')
  assert.equal(pilotIdFromHash('#pilot/9223372036854775807'), '9223372036854775807')
  for (const value of ['', '#pilot/0', '#pilot/-1', '#pilot/1/extra', '#pilot/abc', '#pilot/01', '#pilot/9223372036854775808', '#pilot/99999999999999999999']) {
    assert.equal(pilotIdFromHash(value), null)
  }
  for (const value of [0, -1, 1.5, Number.MAX_SAFE_INTEGER + 1, '0', '01', 'abc', '9223372036854775808']) {
    assert.throws(() => pilotHash(value), TypeError)
  }
})
