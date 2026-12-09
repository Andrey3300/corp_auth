import test from 'node:test'
import assert from 'node:assert/strict'
import { groupSkills, skillLevel, skillName } from '../src/skillPresentation.js'

test('only observed skills are grouped, with static and ESI name fallbacks', () => {
  const items = [{ skill_id: 3300, trained_skill_level: 5 }, { skill_id: 33407, trained_skill_level: 1 },
    { skill_id: 999999999, trained_skill_level: 0 }]
  const groups = groupSkills(items, { 'skill_id:3300': 'Орудия' })
  assert.deepEqual(groups.map(group => group.name), ['Gunnery', 'Neural Enhancement', 'Неизвестная группа'])
  assert.deepEqual(groups.map(group => group.items.length), [1, 1, 1])
  assert.equal(groups[0].items[0].name, 'Орудия')
  assert.equal(groups[1].items[0].name, 'Advanced Infomorph Psychology')
  assert.equal(groups[2].items[0].name, 'Навык #999999999')
  assert.equal(skillName({ skill_id: 999999999 }, { 'skill_id:999999999': 'From ESI' }), 'From ESI')
  assert.deepEqual(groupSkills([], {}), [])
})

test('only actual integer levels zero through five are rendered as levels', () => {
  for (const value of [0, 1, 2, 3, 4, 5]) assert.equal(skillLevel(value), value)
  for (const value of [null, undefined, -1, 6, 2.5, '4', true, NaN]) assert.equal(skillLevel(value), null)
})
