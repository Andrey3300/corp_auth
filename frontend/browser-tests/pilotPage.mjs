// Synthetic browser regression: no real CCP, database or user account is used.
// Start the Vite server separately and set CHROMIUM_BIN to a Chromium executable.
import assert from 'node:assert/strict'
import { chromium } from 'playwright-core'

const base = process.env.UI_BASE_URL || 'http://127.0.0.1:4173'
const executablePath = process.env.CHROMIUM_BIN
if (!executablePath) throw new Error('Set CHROMIUM_BIN to a locally installed Chromium executable')
const browser = await chromium.launch({ executablePath, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU', timezoneId: 'UTC' })
const page = await context.newPage()
page.setDefaultTimeout(8000)
const errors = []
page.on('pageerror', error => errors.push(error.message))
const requests = []
let slowDonations = false, notifySlowRequest = () => {}, denyStructure = false
let locationRevalidation = null
const mod = (key, label, details = []) => ({ key, label, status: 'ok', last_success: 1760000000, complete: true, details })
const categories = [
  { id: 'pilot_finance', label: 'Личные финансы', modules: [mod('wallet', 'Баланс'), mod('journal', 'Журнал кошелька')] },
  { id: 'pilot_skills', label: 'Навыки и клоны', modules: [mod('skills', 'Навыки'), mod('skillqueue', 'Очередь навыков')] },
  { id: 'pilot_location', label: 'Местоположение', modules: [mod('location', 'Местоположение', [
    { key: 'location_structure', label: 'Узнать название структуры', id_field: 'structure_id', available: true },
  ]), mod('ship', 'Текущий корабль')] },
  { id: 'pilot_career', label: 'Карьера', modules: [mod('titles', 'Корпоративные звания'), mod('medals', 'Медали')] },
]
const donations = Array.from({ length: 61 }, (_, index) => ({ id: 1000 - index, date: '2025-01-01T00:00:00Z',
  ref_type: 'player_donation', description: `Transfer ${index + 1}`, amount: 100 }))
const bounty = [{ id: 6000, date: '2026-01-01T00:00:00Z', ref_type: 'bounty_prizes', description: 'Bounty fixture' }]
const history = [
  { record_id: 1, corporation_id: 100, corporation_name: 'Old Corporation', start_date: '2020-01-01T00:00:00Z' },
  { record_id: 3, corporation_id: 300, corporation_name: 'Latest Corporation', start_date: '2022-01-01T00:00:00Z' },
  { record_id: 2, corporation_id: 200, corporation_name: 'Middle Corporation', start_date: '2021-01-01T00:00:00Z' },
]
const responseHeaders = { 'content-type': 'application/json; charset=utf-8', 'x-korpus-build': 'korpus-pilot-5' }
const reply = (route, body, status = 200) => route.fulfill({ status, headers: responseHeaders, body: JSON.stringify(body) })
await page.route('**/api/**', async route => {
  const request = route.request()
  const url = new URL(request.url())
  requests.push(url.pathname + url.search)
  try {
    if (url.pathname === '/api/session') return await reply(route, { mode: 'live', build: 'korpus-pilot-5', authenticated: true,
      csrf: 'test-csrf', user: { id: 'synthetic', name: 'Test Pilot', is_admin: false, needs_mfa: false }, characters: [] })
    if (url.pathname === '/api/corporations') return await reply(route, [])
    if (url.pathname.endsWith('/portrait')) return await route.fulfill({ status: 404 })
    if (url.pathname === '/api/pilots/80000001') return await reply(route, { pilot: { id: 80000001, name: 'Тестовый пилот',
      corporation_name: 'Test Corp', owned: true, linked: true }, enabled: true, categories, authorized: true, sharing_state: 'ready' })
    if (url.pathname.endsWith('/public/corporation_history')) return await reply(route, { items: history, status: 'ok', last_success: 1760000000 })
    if (url.pathname.endsWith('/details/location_structure/12345')) return await (denyStructure
      ? reply(route, { detail: 'ESI отказал в доступе' }, 403)
      : reply(route, { items: { name: 'Доступная структура' }, status: 'ok', version_count: 0 }))
    if (url.pathname.includes('/data/')) {
      const key = url.pathname.split('/').at(-1), offset = Number(url.searchParams.get('offset') || 0), limit = Number(url.searchParams.get('limit') || 50)
      let data, names = {}, filter
      if (key === 'wallet') data = 123
      if (key === 'journal') {
        filter = url.searchParams.get('journal_filter') || 'all'
        if (slowDonations && filter === 'donations') { notifySlowRequest(); await new Promise(resolve => setTimeout(resolve, 800)) }
        data = filter === 'donations' ? donations : filter === 'bounty' ? bounty : [...bounty, ...donations]
      }
      if (key === 'skills') data = { total_sp: 4321000, unallocated_sp: 1000, skills: [
        { skill_id: 3300, trained_skill_level: 4, active_skill_level: 3 },
        { skill_id: 33407, trained_skill_level: 2, active_skill_level: 2 },
        { skill_id: 9999999, trained_skill_level: 0 },
      ] }
      if (key === 'skillqueue') data = [
        { skill_id: 33407, queue_position: 0, finished_level: 3, finish_date: '2027-01-02T12:00:00Z' },
        { skill_id: 3300, queue_position: 1, finished_level: 5 },
      ]
      if (key === 'location') {
        data = { solar_system_id: 30000142, structure_id: 12345 }; names = { 'solar_system_id:30000142': 'Jita' }
        if (locationRevalidation) {
          locationRevalidation.reads += 1
          if (locationRevalidation.reads === 2) {
            // This success was prepared before revocation but arrives after it.
            locationRevalidation.staleStarted(); await locationRevalidation.staleGate
          } else if (locationRevalidation.denied) {
            locationRevalidation.deniedStarted(); await locationRevalidation.deniedGate
            return await reply(route, { detail: 'Роль отозвана' }, 404)
          }
        }
      }
      if (key === 'ship') { data = { ship_type_id: 627, ship_item_id: 123456, ship_name: String.raw`u'\u30e0 [28] SC'` }; names = { 'ship_type_id:627': 'Thorax' } }
      if (key === 'titles') data = [
        { title_id: 1, name: '<color=0xffffffff><b>Main</color>' },
        { title_id: 2, name: '<script>window.__xss=1</script><b>Title</b>' },
      ]
      if (key === 'medals') data = [{ medal_id: 1, name: '<b>Literal medal name</b>' }]
      if (data === undefined) return await reply(route, { detail: 'unexpected mock module' }, 404)
      return await reply(route, { items: Array.isArray(data) ? data.slice(offset, offset + limit) : data,
        total: Array.isArray(data) ? data.length : null, offset, complete: true, status: 'ok', names,
        ...(key === 'location' && locationRevalidation?.reads === 1 ? { names_pending: true } : {}),
        ...(key === 'journal' ? { journal_filter: filter } : {}) })
    }
    await reply(route, { detail: 'unexpected mock path' }, 404)
  } catch (error) {
    // A delayed request can be aborted by the UI when the selection changes.
    if (!String(error).includes('Target page, context or browser has been closed') &&
        !String(error).includes('Route is already handled') && !String(error).includes('Invalid InterceptionId')) throw error
  }
})

const category = name => page.locator('.pilot-category-nav').getByRole('button', { name, exact: true })
const tab = name => page.locator('.pilot-module-tabs').getByRole('button', { name, exact: true })
const waitText = async (selector, text) => page.locator(selector).getByText(text, { exact: false }).first().waitFor()

try {
  await page.goto(`${base}/#pilot/80000001`)
  await page.getByRole('heading', { name: 'Тестовый пилот' }).waitFor()
  await page.getByRole('button', { name: 'История корпораций' }).click()
  const rows = page.locator('.pilot-timeline .pilot-record')
  await rows.first().waitFor()
  assert.equal(await rows.count(), 3)
  assert.match(await rows.nth(0).innerText(), /Latest Corporation[\s\S]*Выход: неизвестно/)
  assert.match(await rows.nth(1).innerText(), /Middle Corporation[\s\S]*Выход:.*по следующей записи/)
  assert.match(await rows.nth(2).innerText(), /Old Corporation[\s\S]*Вступление:[\s\S]*Выход:/)

  await category('Карьера').click()
  await waitText('.pilot-records', 'Main')
  const main = page.locator('.pilot-content .pilot-record').first()
  assert.match(await main.locator('summary').first().innerText(), /^Main/)
  await main.locator('summary').first().click()
  assert.match(await main.innerText(), /Исходный текст ESI/)
  assert.equal(await page.locator('.pilot-content script').count(), 0)
  assert.equal(await page.evaluate(() => window.__xss), undefined)
  await tab('Медали').click()
  await waitText('.pilot-records', '<b>Literal medal name</b>')
  await page.locator('.pilot-content .pilot-record summary').first().click()
  assert.match(await page.locator('.pilot-content .pilot-record').first().innerText(), /<b>Literal medal name<\/b>/)
  assert.equal(await page.locator('.pilot-content .pilot-raw').count(), 0)

  await category('Местоположение').click()
  await waitText('.pilot-object', 'Jita')
  assert.match(await page.locator('.pilot-object').innerText(), /12345/)
  await page.getByRole('button', { name: 'Узнать название структуры' }).click()
  await waitText('.pilot-detail', 'Доступная структура')
  await tab('Текущий корабль').click()
  await waitText('.pilot-object', 'ム [28] SC')
  assert.match(await page.locator('.pilot-object').innerText(), /Thorax/)
  await page.locator('.pilot-raw summary').click()
  assert.match(await page.locator('.pilot-raw').innerText(), /\\u30e0/)
  // A structure-name denial is not itself a denial of the parent location.
  denyStructure = true
  await tab('Местоположение').click()
  await waitText('.pilot-object', 'Jita')
  await page.getByRole('button', { name: 'Узнать название структуры' }).click()
  await waitText('.pilot-object', 'Jita')
  await waitText('.pilot-object', 'ESI отказал в доступе')
  assert.match(await page.locator('.pilot-object').innerText(), /12345/)

  await category('Навыки и клоны').click()
  await page.getByRole('navigation', { name: 'Группы навыков' }).waitFor()
  await page.locator('.skill-groups').getByRole('button', { name: /Gunnery/ }).click()
  const learned = page.locator('.skill-list .skill-entry').first()
  assert.match(await learned.innerText(), /Gunnery[\s\S]*Активный уровень: 3/)
  assert.equal(await learned.locator('.skill-squares i').count(), 5)
  assert.equal(await learned.locator('.skill-squares i.filled').count(), 4)
  assert.equal(await learned.locator('.skill-level').getAttribute('aria-label'), 'Изученный уровень: 4 из 5')
  await page.locator('.skill-groups').getByRole('button', { name: /Неизвестная группа/ }).click()
  await waitText('.skill-list', 'Навык #9999999')
  await tab('Очередь навыков').click()
  await waitText('.skill-queue', 'Advanced Infomorph Psychology')
  const queued = page.locator('.skill-queue-list .skill-entry')
  assert.match(await queued.nth(0).innerText(), /Advanced Infomorph Psychology/)
  assert.match(await queued.nth(1).innerText(), /Gunnery/)
  assert.equal(await queued.first().locator('.skill-level').getAttribute('aria-label'), 'Целевой уровень: 3 из 5')
  assert.equal(await queued.first().locator('.skill-squares i.filled').count(), 3)

  await category('Личные финансы').click()
  await tab('Журнал кошелька').click()
  await page.locator('#pilot-journal-filter').selectOption('donations')
  await waitText('.pilot-records', 'Transfer 1')
  assert.match(await page.locator('.pilot-pagination').innerText(), /1–50 из 61/)
  await page.getByRole('button', { name: 'Дальше', exact: true }).click()
  await waitText('.pilot-records', 'Transfer 51')
  assert.match(await page.locator('.pilot-pagination').innerText(), /51–61 из 61/)
  assert.ok(requests.some(url => url.includes('journal_filter=donations') && url.includes('offset=50')))

  // Out-of-order responses must not display a prior filter's private results.
  await page.locator('#pilot-journal-filter').selectOption('all')
  await waitText('.pilot-records', 'Bounty fixture')
  slowDonations = true
  const slowStarted = new Promise(resolve => { notifySlowRequest = resolve })
  await page.locator('#pilot-journal-filter').selectOption('donations')
  await slowStarted
  await page.locator('#pilot-journal-filter').selectOption('bounty')
  await waitText('.pilot-records', 'Bounty fixture')
  await page.waitForTimeout(1100)
  assert.equal(await page.locator('.pilot-records').getByText('Transfer 1', { exact: true }).count(), 0)
  assert.equal(await page.locator('#pilot-journal-filter').inputValue(), 'bounty')
  assert.match(await page.locator('.pilot-pagination').innerText(), /1–1 из 1/)

  for (const width of [320, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    const checkWidth = async section => {
      const sizes = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }))
      assert.ok(sizes.scroll <= sizes.client + 1, `horizontal overflow in ${section} at ${width}px: ${JSON.stringify(sizes)}`)
    }
    await category('Навыки и клоны').click()
    await tab('Навыки').click()
    await page.getByRole('navigation', { name: 'Группы навыков' }).waitFor()
    await checkWidth('skills')
    await tab('Очередь навыков').click()
    await waitText('.skill-queue', 'Advanced Infomorph Psychology')
    await checkWidth('queue')
    await category('Местоположение').click()
    await tab('Текущий корабль').click()
    await waitText('.pilot-object', 'ム [28] SC')
    await checkWidth('ship')
    await category('Личные финансы').click()
    await tab('Журнал кошелька').click()
    await page.locator('#pilot-journal-filter').waitFor()
    await checkWidth('journal')
    await category('Карьера').click()
    await tab('Корпоративные звания').click()
    await waitText('.pilot-records', 'Main')
    await checkWidth('titles and public history')
  }
  // A child-detail refusal during an earlier parent read can signal a revoked
  // site role. The late success must not flash private location data again.
  let releaseStale, releaseDenied, staleStarted, deniedStarted
  const staleGate = new Promise(resolve => { releaseStale = resolve })
  const deniedGate = new Promise(resolve => { releaseDenied = resolve })
  const staleStartedPromise = new Promise(resolve => { staleStarted = resolve })
  const deniedStartedPromise = new Promise(resolve => { deniedStarted = resolve })
  locationRevalidation = { reads: 0, denied: false, staleGate, deniedGate, staleStarted, deniedStarted }
  await category('Местоположение').click()
  await tab('Местоположение').click()
  await waitText('.pilot-object', 'Jita')
  await Promise.race([staleStartedPromise, new Promise((_, reject) => setTimeout(() => reject(new Error('No pending location revalidation')), 10000))])
  locationRevalidation.denied = true
  await page.getByRole('button', { name: 'Узнать название структуры' }).click()
  await page.locator('.pilot-object').waitFor({ state: 'hidden' })
  releaseStale()
  await Promise.race([deniedStartedPromise, new Promise((_, reject) => setTimeout(() => reject(new Error('No parent access recheck')), 5000))])
  await page.waitForTimeout(300)
  assert.equal(await page.locator('.pilot-content').getByText('Jita', { exact: false }).count(), 0)
  releaseDenied()
  await waitText('.pilot-empty', 'Раздел недоступен')
  assert.equal(await page.locator('.pilot-content').getByText('Jita', { exact: false }).count(), 0)

  assert.deepEqual(errors, [])
  console.log('Synthetic pilot-page browser checks passed (history, titles, location, ship, skills, queue, archive filter/race, role revocation, 320/1440px).')
} finally {
  await browser.close()
}
