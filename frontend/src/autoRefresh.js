// This refreshes the site's cached data, not CCP ESI. The server schedules ESI
// requests separately and enforces the per-module cache intervals.
export const SCREEN_REFRESH_MS = 5 * 60 * 1000

export function watchScreenRefresh(refresh, { doc = document, timers = window } = {}) {
  let timer = null
  let stopped = false
  let hidden = doc.hidden

  function cancelTimer() {
    if (timer !== null) timers.clearTimeout(timer)
    timer = null
  }
  function schedule() {
    if (stopped || doc.hidden) return
    timer = timers.setTimeout(() => {
      timer = null
      refresh()
      schedule()
    }, SCREEN_REFRESH_MS)
  }
  function visibilityChanged() {
    if (hidden === doc.hidden) return
    hidden = doc.hidden
    cancelTimer()
    if (!hidden && !stopped) {
      // Re-read the local snapshot when returning to a background tab.
      refresh()
      schedule()
    }
  }
  doc.addEventListener('visibilitychange', visibilityChanged)
  schedule()
  return () => {
    stopped = true
    cancelTimer()
    doc.removeEventListener('visibilitychange', visibilityChanged)
  }
}
