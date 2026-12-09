import test from 'node:test'
import assert from 'node:assert/strict'
import { recordTitle, recordMeta, readableType, resolvableField, resolvedName } from '../src/recordPresentation.js'

test('asset and skill summaries use resolved names but retain safe fallback', () => {
  assert.equal(recordTitle({ type_id: 34, item_id: 999 }, 0, { 'type_id:34': 'Тритан' }), 'Тритан')
  assert.equal(recordTitle({ type_id: 34, item_id: 999 }, 0), 'Тип #34')
  assert.equal(recordTitle({ skill_id: 3300 }, 3, { 'skill_id:3300': 'Навык' }), 'Навык')
  assert.equal(recordTitle({ corporation_name: 'Corp' }, 0), 'Corp')
  assert.equal(resolvedName('item_id', 999, { 'item_id:999': 'must not be used' }), '')
})

test('record metadata is readable and never substitutes an unknown location', () => {
  assert.equal(recordMeta({ quantity: 15, location_type: 'station', location_id: 6001 }, { 'location_id:6001': 'Станция' }), '15 шт. · Станция')
  assert.equal(recordMeta({ quantity: 2, location_id: 999 }, {}), '2 шт.')
  assert.equal(recordMeta({ quantity: 2, location_type: 'item', location_id: 6001 }, { 'location_id:6001': 'wrong' }), '2 шт.')
  assert.equal(readableType('daily_goal_payouts'), 'Награда за ежедневное задание')
  assert.equal(readableType('unknown_kind'), 'unknown kind')
})

test('entity summaries prefer verified names and keep meaningful ID fallback', () => {
  assert.equal(recordTitle({ contact_id: 123 }, 0, { 'contact_id:123': 'Pilot' }), 'Pilot')
  assert.equal(recordTitle({ contact_id: 123 }, 0), 'Контакт #123')
  assert.equal(recordTitle({ solar_system_id: 3001 }, 0, { 'solar_system_id:3001': 'Jita' }), 'Jita')
  assert.equal(recordTitle({ type_id: 34, contact_id: 123 }, 0, { 'contact_id:123': 'Pilot' }), 'Тип #34')
  assert.equal(recordTitle({ location_type: 'item', location_id: 6001 }, 0, { 'location_id:6001': 'wrong' }), 'Запись 1')
  assert.equal(recordTitle({ recipient_type: 'character', recipient_id: 777 }, 0, { 'recipient_id:777': 'Pilot' }), 'Pilot')
  assert.equal(recordTitle({ recipient_type: 'mailing_list', recipient_id: 777 }, 0, { 'recipient_id:777': 'Pilot' }), 'Получатель #777')
  assert.equal(resolvableField('recipient_id', { recipient_type: 'mailing_list' }), false)
  assert.equal(resolvableField('recipient_id', { recipient_type: 'character' }), true)
})
