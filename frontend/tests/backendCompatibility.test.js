import test from 'node:test'
import assert from 'node:assert/strict'
import { compatibleApiResponse, compatibleSession, EXPECTED_BUILD } from '../src/backendCompatibility.js'

const response = (status, build) => ({
  ok: status >= 200 && status < 300,
  headers: new Headers(build === undefined ? {} : { 'X-Korpus-Build': build }),
})

test('only this live backend can provide successful API data', () => {
  assert.equal(compatibleApiResponse(response(200, EXPECTED_BUILD)), true)
  assert.equal(compatibleApiResponse(response(200)), false)
  assert.equal(compatibleApiResponse(response(200, 'old-build')), false)
  assert.equal(compatibleApiResponse(response(403, EXPECTED_BUILD)), true)
  assert.equal(compatibleApiResponse(response(403, 'old-build')), false)
  // A proxy can return an error without a backend header; no data is accepted.
  assert.equal(compatibleApiResponse(response(502)), true)
})

test('a session must explicitly identify the matching live build', () => {
  assert.equal(compatibleSession({ mode: 'live', build: EXPECTED_BUILD }), true)
  assert.equal(compatibleSession({ mode: 'demo', build: EXPECTED_BUILD }), false)
  assert.equal(compatibleSession({ mode: 'live' }), false)
  assert.equal(compatibleSession(null), false)
})
