import test from 'node:test'
import assert from 'node:assert/strict'
import { blueprintQuantity, blueprintRuns, recordTitle, recordMeta, readableType, resolvableField, resolvedName, skinrName, skinrRuns, skinrType, standingName, standingTitle, standingType, standingValue } from '../src/recordPresentation.js'
import { STANDING_NAMES } from '../src/pilotdata/standingCatalog.js'

test('asset and skill summaries use resolved names but retain safe fallback', () => {
  assert.equal(recordTitle({ type_id: 34, item_id: 999 }, 0, { 'type_id:34': 'Тритан' }), 'Тритан')
  assert.equal(recordTitle({ type_id: 34, item_id: 999 }, 0), 'Тип #34')
  assert.equal(recordTitle({ skill_id: 3300 }, 3, { 'skill_id:3300': 'Навык' }), 'Навык')
  assert.equal(recordTitle({ corporation_name: 'Corp' }, 0), 'Corp')
  assert.equal(resolvedName('item_id', 999, { 'item_id:999': 'must not be used' }), '')
})

test('EVE title formatting is only interpreted in the corporate titles section', () => {
  const item = { name: '<color=0xffffffff><b>Main</color>' }
  assert.equal(recordTitle(item, 0), item.name)
  assert.equal(recordTitle(item, 0, {}, true), 'Main')
  assert.equal(recordTitle({ title: '<b>A contract name</b>' }, 0), '<b>A contract name</b>')
  assert.equal(recordTitle({ name: '<script>bad()</script><b>Title</b>' }, 0, {}, true), '<script>bad()</script>Title')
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

test('blueprint sentinels are not negative quantities and runs are not invented', () => {
  assert.equal(blueprintQuantity(-1), '1 оригинал')
  assert.equal(blueprintQuantity(-2), '1 копия')
  assert.match(blueprintQuantity(1000), /1.*000 шт\. \(стопка\)/)
  assert.equal(blueprintQuantity(-3), 'Неизвестный код ESI: -3')
  assert.equal(blueprintQuantity(null), 'Не указано')
  assert.equal(blueprintRuns({ quantity: -1, runs: -1 }), 'Не ограничены')
  assert.equal(blueprintRuns({ quantity: -2, runs: 17 }), '17')
  assert.equal(blueprintRuns({ quantity: -2, runs: 0 }), '0')
  assert.match(blueprintRuns({ quantity: -2, runs: -1 }), /Неизвестно.*противоречивый код ESI -1/)
  assert.match(blueprintRuns({ quantity: 4, runs: -1 }), /Неизвестно.*код ESI -1/)
  assert.match(blueprintRuns({ quantity: -3, runs: -1 }), /Неизвестно.*код ESI -1/)
  assert.match(blueprintRuns({ quantity: -1, runs: 7 }), /7.*противоречит/)
  assert.equal(blueprintRuns({ quantity: -2 }), 'Не указаны')
  assert.match(recordMeta({ quantity: -1, runs: -1 }, {}, 'blueprints'), /1 оригинал · Циклы: Не ограничены/)
  assert.match(recordMeta({ quantity: -2, runs: 7 }, {}, 'blueprints'), /1 копия · Циклы: 7/)
  assert.doesNotMatch(recordMeta({ quantity: -2, runs: 7 }, {}, 'blueprints'), /-2 шт/)
  assert.equal(recordMeta({ quantity: -2 }), '-2 шт.') // not a blueprint in a different module
  assert.equal(recordMeta({ amount: 1234567 }), '1.234.567 ISK')
})

test('SKINR uses component IDs from its own SDE and only observed runs', () => {
  assert.equal(skinrName(53), 'Plasmic Hepatizon')
  assert.equal(recordTitle({ component_id: 53, type: 'nanocoating' }, 0, { 'type_id:53': 'wrong type' }, false, 'skinr_components'), 'Plasmic Hepatizon')
  assert.equal(recordTitle({ component_id: 987654321 }, 0, {}, false, 'skinr_components'), 'Неизвестный компонент SKINR #987654321')
  assert.equal(recordTitle({ component_id: null }, 0, {}, false, 'skinr_components'), 'Неизвестный компонент SKINR')
  assert.equal(skinrType('nanocoating'), 'Нанопокрытие')
  assert.equal(skinrType('future_type'), 'Тип: future_type')
  assert.equal(skinrRuns({ unlimited: true }), 'не ограничены')
  assert.equal(skinrRuns({ remaining: 13 }), '13')
  assert.equal(skinrRuns({ unlimited: false, remaining: 0 }), '0')
  assert.equal(skinrRuns({ unlimited: false }), 'не указаны')
  assert.equal(skinrRuns({ remaining: -1 }), 'не указаны')
  assert.equal(skinrRuns(null), 'не указаны')
  assert.match(skinrRuns({ unlimited: true, remaining: 3 }), /остаток по ESI: 3/)
  assert.equal(recordMeta({ type: 'nanocoating', runs: { unlimited: true } }, {}, 'skinr_components'), 'Нанопокрытие · Циклы: не ограничены')
})

test('standings use a type-matched offline NPC index, not a made-up change', () => {
  const faction = { from_type: 'faction', from_id: 500001, standing: -1.23456789 }
  const corp = { from_type: 'npc_corp', from_id: 1000061, standing: 0 }
  const agent = { from_type: 'agent', from_id: 3009841, standing: 0.1 }
  assert.equal(standingName(faction, STANDING_NAMES), 'Caldari State')
  assert.equal(standingName(corp, STANDING_NAMES), 'Freedom Extension')
  assert.equal(standingName(agent, STANDING_NAMES), 'Pausent Ansin')
  assert.equal(standingName({ ...faction, from_type: 'agent' }, STANDING_NAMES), '')
  assert.equal(standingName({ ...agent, from_type: 'unknown' }, STANDING_NAMES), '')
  assert.equal(standingTitle({ from_type: 'agent', from_id: 999999999 }, STANDING_NAMES), 'Агент #999999999')
  assert.equal(standingTitle({ from_type: 'unknown', from_id: 500001 }, STANDING_NAMES), 'Неизвестный тип #500001')
  assert.equal(standingType('npc_corp'), 'Корпорация NPC')
  assert.equal(standingValue(-1.23456789), '-1.23456789')
  assert.equal(standingValue(null), 'не указано')
  assert.equal(recordMeta(faction, {}, 'standings'), 'Фракция · Отношение в снимке: -1.23456789')
})

test('personal contract heading uses issuer and assignee without inventing a recipient', () => {
  const item = { issuer_id: 111, assignee_id: 222, title: 'Real title' }
  const names = { 'issuer_id:111': 'Example Issuer', 'assignee_id:222': 'Example Recipient' }
  assert.equal(recordTitle(item, 0, names, false, 'contracts'), 'Example Issuer - Example Recipient')
  assert.equal(recordTitle(item, 0, {}, false, 'contracts'), 'Издатель #111 - Получатель #222')
  assert.equal(recordTitle({ issuer_id: 111, assignee_id: 0, acceptor_id: 222 }, 0, names, false, 'contracts'), 'Example Issuer - Получатель: не указан')
  assert.equal(recordTitle({ contract_id: 8 }, 0, {}, false, 'contracts'), 'Издатель: не указан - Получатель: не указан')
  assert.match(recordMeta(item, names, 'contracts'), /Real title/)
})
