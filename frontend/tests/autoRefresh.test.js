import test from 'node:test'
import assert from 'node:assert/strict'
import { SCREEN_REFRESH_MS, watchScreenRefresh } from '../src/autoRefresh.js'

class FakeTimers {
  now = 0
  nextId = 1
  tasks = new Map()
  setTimeout(fn, delay) {
    const id = this.nextId++
    this.tasks.set(id, { fn, due: this.now + delay })
    return id
  }
  clearTimeout(id) { this.tasks.delete(id) }
  advance(ms) {
    const target = this.now + ms
    while (true) {
      const next = [...this.tasks.entries()].sort((a, b) => a[1].due - b[1].due)[0]
      if (!next || next[1].due > target) break
      this.tasks.delete(next[0])
      this.now = next[1].due
      next[1].fn()
    }
    this.now = target
  }
}

class FakeDocument {
  constructor(hidden = false) { this.hidden = hidden; this.listeners = new Set() }
  addEventListener(name, fn) { if (name === 'visibilitychange') this.listeners.add(fn) }
  removeEventListener(name, fn) { if (name === 'visibilitychange') this.listeners.delete(fn) }
  changeVisibility(hidden) {
    this.hidden = hidden
    for (const fn of this.listeners) fn()
  }
}

test('refreshes after five minutes while visible and stops on cleanup', () => {
  const timers = new FakeTimers()
  const doc = new FakeDocument()
  let count = 0
  const stop = watchScreenRefresh(() => { count++ }, { timers, doc })
  timers.advance(SCREEN_REFRESH_MS - 1)
  assert.equal(count, 0)
  timers.advance(1)
  assert.equal(count, 1)
  timers.advance(SCREEN_REFRESH_MS)
  assert.equal(count, 2)
  stop()
  assert.equal(timers.tasks.size, 0)
  assert.equal(doc.listeners.size, 0)
  timers.advance(SCREEN_REFRESH_MS)
  doc.changeVisibility(true)
  doc.changeVisibility(false)
  assert.equal(count, 2)
})

test('pauses in the background and refreshes once when the tab becomes visible', () => {
  const timers = new FakeTimers()
  const doc = new FakeDocument()
  let count = 0
  const stop = watchScreenRefresh(() => { count++ }, { timers, doc })
  timers.advance(SCREEN_REFRESH_MS - 1)
  doc.changeVisibility(true)
  assert.equal(timers.tasks.size, 0)
  timers.advance(SCREEN_REFRESH_MS * 3)
  assert.equal(count, 0)
  doc.changeVisibility(false)
  assert.equal(count, 1)
  doc.changeVisibility(false) // a redundant event must not reload twice
  assert.equal(count, 1)
  timers.advance(SCREEN_REFRESH_MS)
  assert.equal(count, 2)
  stop()
})

test('a page opened in the background waits until it is visible', () => {
  const timers = new FakeTimers()
  const doc = new FakeDocument(true)
  let count = 0
  const stop = watchScreenRefresh(() => { count++ }, { timers, doc })
  timers.advance(SCREEN_REFRESH_MS * 2)
  assert.equal(count, 0)
  doc.changeVisibility(false)
  assert.equal(count, 1)
  timers.advance(SCREEN_REFRESH_MS)
  assert.equal(count, 2)
  stop()
})
