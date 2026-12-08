import test from 'node:test'
import assert from 'node:assert/strict'
import { completeSnapshot, snapshotCount, structureCounts } from '../src/structureCounts.js'

const failed = { status: 'error', last_success: null, complete: false }
const success = { status: 'ok', last_success: 100, complete: true }
const afterError = { ...success, status: 'error', last_error: 'HTTP 403' }
const data = (state, items = []) => ({ state, items })

test('403, a missing state or an incomplete first snapshot must not appear as zero', () => {
  assert.deepEqual(structureCounts(data(failed), data(failed)), { upwell: null, pos: null, total: null })
  assert.deepEqual(structureCounts(undefined, data(success)), { upwell: null, pos: 0, total: null })
  assert.equal(completeSnapshot({ status: 'partial', last_success: 100, complete: false }), false)
  assert.equal(snapshotCount(success, undefined), null)
  assert.equal(snapshotCount(success, -1), null)
  assert.equal(snapshotCount(success, '0'), null)
})

test('only an accepted complete empty snapshot is zero', () => {
  assert.deepEqual(structureCounts(data(success), data(success)), { upwell: 0, pos: 0, total: 0 })
  assert.deepEqual(structureCounts(data(success, [{ structure_id: 1 }]), data(failed)), { upwell: 1, pos: null, total: null })
})

test('a failed refresh keeps the last complete counts, which may now be stale', () => {
  assert.deepEqual(structureCounts(data(afterError, [{ structure_id: 1 }, { structure_id: 2 }]), data(afterError)),
    { upwell: 2, pos: 0, total: 2 })
  // No response from the website is not equivalent to an empty ESI result.
  assert.equal(structureCounts(data(afterError), { state: success }).total, null)
})
