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

test('queue squares distinguish observed trained levels from explicitly observed targets', async () => {
  const { levelSquareStates, queueTargetLevel, queuedSkillLevel, trainedLevels } = await import('../src/skillPresentation.js')
  const levels = trainedLevels([
    { skill_id: 3300, trained_skill_level: 2 },
    { skill_id: 3301, trained_skill_level: 0 },
    { skill_id: 3302, trained_skill_level: 3 },
    { skill_id: 3302, trained_skill_level: 4 },
    { skill_id: 3303, trained_skill_level: '4' },
  ])
  assert.equal(queuedSkillLevel({ skill_id: 3300 }, levels), 2)
  assert.equal(queuedSkillLevel({ skill_id: 3301 }, levels), 0)
  assert.equal(queuedSkillLevel({ skill_id: 3302 }, levels), null)
  assert.equal(queuedSkillLevel({ skill_id: 3303 }, levels), null)
  assert.equal(queuedSkillLevel({ skill_id: 9999 }, levels), null)
  assert.equal(queuedSkillLevel({ skill_id: true }, levels), null)
  assert.deepEqual(levelSquareStates(2, 5), ['filled', 'filled', 'empty', 'empty', 'planned'])
  assert.deepEqual(levelSquareStates(null, 3), ['empty', 'empty', 'planned', 'empty', 'empty'])
  assert.deepEqual(levelSquareStates(0, 1), ['planned', 'empty', 'empty', 'empty', 'empty'])
  assert.deepEqual(levelSquareStates(3, 2), ['filled', 'filled', 'filled', 'empty', 'empty']) // snapshots can disagree
  assert.deepEqual(levelSquareStates(null, 9), ['empty', 'empty', 'empty', 'empty', 'empty'])
  assert.equal(queueTargetLevel(0), null)
})

test('queue rows only accumulate their own observed targets, never fill gaps or other skills', async () => {
  const { levelSquareStates, queuedTargetsByRow } = await import('../src/skillPresentation.js')
  const targets = queuedTargetsByRow([
    { skill_id: 12, finished_level: 1 },
    { skill_id: 13, finished_level: 2 },
    { skill_id: 12, finished_level: 3 },
    { skill_id: 12, finished_level: 3 },
    { skill_id: 12, finished_level: null },
    { skill_id: null, finished_level: 4 },
    { skill_id: null, finished_level: 5 },
    { skill_id: 13, finished_level: 5 },
  ])
  assert.deepEqual(targets, [[1], [2], [1, 3], [1, 3], [1, 3], [4], [5], [2, 5]])
  assert.deepEqual(levelSquareStates(null, 3, targets[2]), ['planned', 'empty', 'planned', 'empty', 'empty'])
  assert.deepEqual(levelSquareStates(1, 3, targets[2]), ['filled', 'empty', 'planned', 'empty', 'empty'])
  assert.deepEqual(levelSquareStates(0, 5, targets[7]), ['empty', 'planned', 'empty', 'empty', 'planned'])
  assert.deepEqual(queuedTargetsByRow(null), [])
  assert.deepEqual(levelSquareStates(null, 2, null), ['empty', 'planned', 'empty', 'empty', 'empty'])
})
