import test from 'node:test'
import assert from 'node:assert/strict'
import { formatMoney, isMoneyField } from '../src/moneyPresentation.js'

test('money groups thousands with dots and keeps nonzero fractional ISK', () => {
  assert.equal(formatMoney(2979000), '2.979.000')
  assert.equal(formatMoney(2979000.5), '2.979.000,5')
  assert.equal(formatMoney(-1234567.89), '-1.234.567,89')
  assert.equal(formatMoney(0), '0')
  assert.equal(formatMoney('9007199254740993'), '9.007.199.254.740.993')
  assert.equal(formatMoney('9007199254740993.123456'), '9.007.199.254.740.993,123456')
  assert.equal(formatMoney(1234.56789), '1.234,56789') // unusual ESI precision is not hidden
  assert.equal(formatMoney('001234.5000'), '1.234,5000')
  assert.equal(formatMoney('.0001'), '0,0001')
  assert.equal(formatMoney(-0), '-0')
  assert.equal(formatMoney(1.2e-7), '0,00000012')
  assert.equal(formatMoney(-1.23e21), '-1.230.000.000.000.000.000.000')
  for (const value of [null, undefined, '', '   ', true, false, {}, '123 ISK', 'Infinity', '1e3', NaN]) {
    assert.equal(formatMoney(value), '—')
  }
})

test('money formatting is limited to monetary field names, never IDs or standings', () => {
  for (const field of ['amount', 'balance', 'unit_price', 'price', 'reward', 'collateral']) assert.equal(isMoneyField(field), true)
  for (const field of ['item_id', 'transaction_id', 'client_id', 'quantity', 'standing', 'runs', 'skill_id']) assert.equal(isMoneyField(field), false)
})
