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
// Control the 30-second permission rechecks without waiting in real time.
await page.clock.install({ time: new Date('2026-12-07T12:00:00Z') })
const errors = []
page.on('pageerror', error => errors.push(error.message))
const requests = []
let slowDonations = false, notifySlowRequest = () => {}, denyStructure = false
let locationRevalidation = null, queueRevalidation = null, skillsMode = 'ok', slowSkills = null, skillRefusalGate = null
const mod = (key, label, details = []) => ({ key, label, status: 'ok', last_success: 1760000000, complete: true, details })
const categories = [
  { id: 'pilot_finance', label: 'Личные финансы', modules: [mod('wallet', 'Баланс'), mod('journal', 'Журнал кошелька'), mod('transactions', 'Рыночные сделки')] },
  { id: 'pilot_assets', label: 'Личные активы', modules: [mod('blueprints', 'Чертежи'), mod('skinr_components', 'Компоненты SKINR')] },
  { id: 'pilot_mail', label: 'Личная почта', modules: [mod('mail', 'Почта')] },
  { id: 'pilot_contacts', label: 'Контакты и отношения', modules: [mod('standings', 'Отношения')] },
  { id: 'pilot_skills', label: 'Навыки и клоны', modules: [mod('skills', 'Навыки'), mod('skillqueue', 'Очередь навыков')] },
  { id: 'pilot_activity', label: 'Активность', modules: [mod('contracts', 'Личные контракты', [
    { key: 'contract_items', label: 'Предметы контракта', id_field: 'contract_id', available: true },
    { key: 'contract_bids', label: 'Ставки аукциона', id_field: 'contract_id', when_field: 'type', when_value: 'auction', available: true },
  ])] },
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
const responseHeaders = { 'content-type': 'application/json; charset=utf-8', 'x-korpus-build': 'korpus-pilot-8' }
const reply = (route, body, status = 200) => route.fulfill({ status, headers: responseHeaders, body: JSON.stringify(body) })
await page.route('**/api/**', async route => {
  const request = route.request()
  const url = new URL(request.url())
  requests.push(url.pathname + url.search)
  try {
    if (url.pathname === '/api/session') return await reply(route, { mode: 'live', build: 'korpus-pilot-8', authenticated: true,
      csrf: 'test-csrf', user: { id: 'synthetic', name: 'Test Pilot', is_admin: false, needs_mfa: false }, characters: [] })
    if (url.pathname === '/api/corporations') return await reply(route, [])
    if (url.pathname.endsWith('/portrait')) return await route.fulfill({ status: 404 })
    if (url.pathname === '/api/pilots/80000001') return await reply(route, { pilot: { id: 80000001, name: 'Тестовый пилот',
      corporation_name: 'Test Corp', owned: true, linked: true }, enabled: true, categories, authorized: true, sharing_state: 'ready' })
    if (url.pathname.endsWith('/public/corporation_history')) return await reply(route, { items: history, status: 'ok', last_success: 1760000000 })
    if (url.pathname.endsWith('/details/location_structure/12345')) return await (denyStructure
      ? reply(route, { detail: 'ESI отказал в доступе' }, 403)
      : reply(route, { items: { name: 'Доступная структура' }, status: 'ok', version_count: 0 }))
    if (url.pathname.endsWith('/details/contract_items/55501')) return await reply(route, {
      items: [{ type_id: 34, quantity: 5, is_included: true }], names: { 'type_id:34': 'Tritanium' }, status: 'ok', version_count: 0,
    })
    if (url.pathname.includes('/data/')) {
      const key = url.pathname.split('/').at(-1), offset = Number(url.searchParams.get('offset') || 0), limit = Number(url.searchParams.get('limit') || 50)
      let data, names = {}, filter
      if (key === 'wallet') data = 1234567.5
      if (key === 'mail') data = []
      if (key === 'transactions') {
        data = [{ type_id: 41001, client_id: 424242, transaction_id: 9876543211, quantity: 1, unit_price: 1234567.125 }]
        names = { 'type_id:41001': 'Synthetic Module', 'client_id:424242': 'Example Trader' }
      }
      if (key === 'blueprints') {
        data = [
          { type_id: 100, item_id: 1, quantity: -1, runs: -1 },
          { type_id: 101, item_id: 2, quantity: -2, runs: 7 },
          { type_id: 102, item_id: 3, quantity: 4, runs: -1 },
        ]
        names = { 'type_id:100': 'Original Blueprint', 'type_id:101': 'Copy Blueprint', 'type_id:102': 'Stack Blueprint' }
      }
      if (key === 'skinr_components') data = { licenses: [
        { component_id: 53, type: 'nanocoating', runs: { unlimited: true } },
        { component_id: 105, type: 'nanocoating', runs: { remaining: 3 } },
        { component_id: 987654321, type: 'pattern', runs: {} },
      ] }
      if (key === 'standings') data = [
        { from_type: 'faction', from_id: 500001, standing: -1.23456789 },
        { from_type: 'npc_corp', from_id: 1000061, standing: 0 },
        { from_type: 'agent', from_id: 3009841, standing: 2.5 },
        { from_type: 'agent', from_id: 987654321, standing: -0.2 },
      ]
      if (key === 'contracts') {
        data = [
          { contract_id: 55501, issuer_id: 111, assignee_id: 222, type: 'item_exchange', price: 1234567, date_issued: '2025-01-03T09:15:00Z' },
          { contract_id: 55502, issuer_id: 111, assignee_id: 0, acceptor_id: 222, type: 'item_exchange' },
        ]
        names = { 'issuer_id:111': 'Example Issuer', 'assignee_id:222': 'Example Recipient', 'acceptor_id:222': 'Example Recipient' }
      }
      if (key === 'journal') {
        filter = url.searchParams.get('journal_filter') || 'all'
        if (slowDonations && filter === 'donations') { notifySlowRequest(); await new Promise(resolve => setTimeout(resolve, 800)) }
        data = filter === 'donations' ? donations : filter === 'bounty' ? bounty : [...bounty, ...donations]
      }
      if (key === 'skills') {
        if (skillsMode === 'denied' || skillsMode === 'not-found') {
          if (skillRefusalGate) await skillRefusalGate
          return await reply(route, { detail: 'Нет разрешения на навыки' }, skillsMode === 'not-found' ? 404 : 403)
        }
        if (skillsMode === 'temporary') return await reply(route, { detail: 'Временная ошибка' }, 503)
        if (skillsMode === 'waiting') return await reply(route, { items: null, status: 'waiting' })
        if (slowSkills) { slowSkills.started(); await slowSkills.gate }
        data = { total_sp: 4321000, unallocated_sp: 1000, skills: [
          { skill_id: 3300, trained_skill_level: 4, active_skill_level: 3 },
          { skill_id: 33407, trained_skill_level: 2, active_skill_level: 2 },
          { skill_id: 9999999, trained_skill_level: 0 },
        ] }
      }
      if (key === 'skillqueue') {
        if (queueRevalidation) {
          queueRevalidation.reads += 1
          if (queueRevalidation.reads === 1) {
            // This success was prepared before revocation but arrives after it.
            queueRevalidation.staleStarted(); await queueRevalidation.staleGate
          } else {
            queueRevalidation.deniedStarted(); await queueRevalidation.deniedGate
            return await reply(route, { detail: 'Роль отозвана' }, 404)
          }
        }
        data = [
          { skill_id: 33407, queue_position: 0, finished_level: 3, finish_date: '2027-01-02T12:00:00Z' },
          { skill_id: 3300, queue_position: 1, finished_level: 5 },
          { skill_id: 33407, queue_position: 2, finished_level: 4 },
          { skill_id: 33407, queue_position: 3, finished_level: 5 },
        ]
      }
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
      if (key === 'ship') { data = { ship_type_id: 627, ship_item_id: 123456, ship_name: String.raw`u'\u03A9 Sample Ship'` }; names = { 'ship_type_id:627': 'Thorax' } }
      if (key === 'titles') data = [
        { title_id: 1, name: '<color=0xffffffff><b>Main</color>' },
        { title_id: 2, name: '<script>window.__xss=1</script><b>Title</b>' },
      ]
      if (key === 'medals') data = [{ medal_id: 1, name: '<b>Literal medal name</b>' }]
      if (data === undefined) return await reply(route, { detail: 'unexpected mock module' }, 404)
      return await reply(route, { items: Array.isArray(data) ? data.slice(offset, offset + limit) : data,
        total: Array.isArray(data) ? data.length : null, offset, complete: true, status: 'ok', last_success: 1760000000, names,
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
const resumeScreen = () => page.evaluate(() => {
  // Simulate leaving and returning to the tab, which triggers the same refresh
  // as a real visibility change without inventing an application-only hook.
  let hidden = true
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
  document.dispatchEvent(new Event('visibilitychange'))
  hidden = false
  document.dispatchEvent(new Event('visibilitychange'))
  delete document.hidden
})

try {
  await page.goto(`${base}/#pilot/80000001`)
  await page.getByRole('heading', { name: 'Тестовый пилот' }).waitFor()
  await waitText('.pilot-balance', '1.234.567,5 ISK')
  await category('Личные активы').click()
  await waitText('.pilot-records', 'Original Blueprint')
  await category('Личная почта').click()
  await page.getByText('Писем в выборке нет').waitFor()
  await category('Личные финансы').click()
  await waitText('.pilot-balance', '1.234.567,5 ISK')
  await page.getByRole('button', { name: 'История корпораций' }).click()
  const rows = page.locator('.pilot-timeline .pilot-record')
  await rows.first().waitFor()
  assert.equal(await rows.count(), 3)
  assert.match(await rows.nth(0).innerText(), /Latest Corporation[\s\S]*Выход: неизвестно/)
  assert.match(await rows.nth(1).innerText(), /Middle Corporation[\s\S]*Выход:.*по следующей записи/)
  assert.match(await rows.nth(2).innerText(), /Old Corporation[\s\S]*Вступление:[\s\S]*Выход:/)

  await waitText('.pilot-balance', '1.234.567,5 ISK')
  await tab('Рыночные сделки').click()
  await waitText('.pilot-records', 'Synthetic Module')
  const transaction = page.locator('.pilot-content .pilot-record').first()
  await transaction.locator('summary').first().click()
  assert.match(await transaction.innerText(), /Цена за единицу[\s\S]*1\.234\.567,125/)
  assert.match(await transaction.innerText(), /9876543211/)
  assert.doesNotMatch(await transaction.innerText(), /9\.876\.543\.211/)

  await category('Личные активы').click()
  await waitText('.pilot-records', 'Original Blueprint')
  const blueprints = page.locator('.pilot-content .pilot-record')
  assert.match(await blueprints.nth(0).innerText(), /1 оригинал · Циклы: Не ограничены/)
  assert.match(await blueprints.nth(1).innerText(), /1 копия · Циклы: 7/)
  assert.match(await blueprints.nth(2).innerText(), /4 шт\. \(стопка\) · Циклы: Неизвестно \(код ESI -1\)/)
  await blueprints.nth(1).locator('summary').first().click()
  assert.doesNotMatch(await blueprints.nth(1).innerText(), /-2 шт|Количество\s+-2/)
  assert.match(await blueprints.nth(1).innerText(), /1 копия \(код ESI: -2\)/)
  await tab('Компоненты SKINR').click()
  await waitText('.pilot-records', 'Plasmic Hepatizon')
  const components = page.locator('.pilot-content .pilot-record')
  assert.match(await components.nth(0).innerText(), /Нанопокрытие · Циклы: не ограничены/)
  assert.match(await components.nth(1).innerText(), /Циклы: 3/)
  assert.match(await components.nth(2).innerText(), /Неизвестный компонент SKINR #987654321[\s\S]*Циклы: не указаны/)
  await components.nth(0).locator('summary').first().click()
  assert.match(await components.nth(0).innerText(), /Plasmic Hepatizon[\s\S]*#53/)

  await category('Контакты и отношения').click()
  await waitText('.pilot-records', 'Caldari State')
  const standings = page.locator('.pilot-content .pilot-record')
  assert.match(await standings.nth(0).innerText(), /Фракция · Отношение в снимке: -1\.23456789/)
  assert.match(await standings.nth(1).innerText(), /Freedom Extension[\s\S]*Корпорация NPC · Отношение в снимке: 0/)
  assert.match(await standings.nth(2).innerText(), /Pausent Ansin[\s\S]*Агент · Отношение в снимке: 2\.5/)
  assert.match(await standings.nth(3).innerText(), /Агент #987654321/)
  assert.match(await page.locator('.pilot-content .pilot-note').innerText(), /не история изменений/)
  await standings.nth(0).locator('summary').first().click()
  assert.match(await standings.nth(0).innerText(), /Источник отношения[\s\S]*Caldari State[\s\S]*#500001/)

  await category('Активность').click()
  await waitText('.pilot-records', 'Example Issuer - Example Recipient')
  const contracts = page.locator('.pilot-content .pilot-record')
  assert.match(await contracts.nth(1).innerText(), /Example Issuer - Получатель: не указан/)
  const contract = contracts.first()
  await contract.locator('summary').first().click()
  const order = await contract.locator('.pilot-record-content').evaluate(element => [...element.children].map(child => child.className))
  assert.match(order[0], /pilot-detail-actions-top/)
  assert.match(order[1], /pilot-fields/)
  await contract.getByRole('button', { name: 'Предметы контракта' }).click()
  await waitText('.pilot-detail', 'Tritanium')
  assert.match(await contract.innerText(), /Цена[\s\S]*1\.234\.567/)
  assert.equal(requests.filter(url => url.includes('/details/contract_items/55501')).length, 1)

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
  await waitText('.pilot-object', 'Ω Sample Ship')
  assert.match(await page.locator('.pilot-object').innerText(), /Thorax/)
  await page.locator('.pilot-raw summary').click()
  assert.match(await page.locator('.pilot-raw').innerText(), /\\u03A9/)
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
  await page.waitForFunction(() => document.querySelector('.skill-queue-list .skill-entry .skill-squares')?.querySelectorAll('.filled').length === 2)
  assert.equal(await queued.first().locator('.skill-level').getAttribute('aria-label'), 'Изученный уровень: 2 из 5; цель очереди: 3 из 5')
  assert.equal(await queued.first().locator('.skill-squares i.filled').count(), 2)
  assert.equal(await queued.first().locator('.skill-squares i.planned').count(), 1)
  assert.equal(await queued.nth(2).locator('.skill-squares i.filled').count(), 2)
  assert.equal(await queued.nth(2).locator('.skill-squares i.planned').count(), 2)
  assert.equal(await queued.nth(3).locator('.skill-squares i.planned').count(), 3)
  assert.equal(await queued.nth(2).locator('.skill-level').getAttribute('aria-label'), 'Изученный уровень: 2 из 5; цель очереди: 4 из 5; другие цели очереди на странице: 3')
  assert.equal(await queued.nth(2).locator('.skill-level').getAttribute('role'), 'img')
  const squareStyle = await queued.first().locator('.skill-squares i.planned').evaluate(element => {
    const style = getComputedStyle(element)
    return { background: style.backgroundColor, shadow: style.boxShadow, animation: style.animationName }
  })
  assert.equal(squareStyle.background, 'rgb(255, 255, 255)')
  assert.match(squareStyle.shadow, /inset/)
  assert.equal(squareStyle.animation, 'none')

  // A temporary outage retains the already authorized snapshot with a warning.
  const skillResponse = status => page.waitForResponse(response => response.url().includes('/data/skills?') && response.status() === status)
  skillsMode = 'temporary'
  let response = skillResponse(503)
  await page.clock.fastForward(30100); await response
  await waitText('.skill-queue .skill-source', 'не удалось повторно проверить')
  assert.equal(await queued.first().locator('.skill-squares i.filled').count(), 2)
  skillsMode = 'ok'
  response = skillResponse(200)
  await page.clock.fastForward(30100); await response
  await page.waitForFunction(() => !document.querySelector('.skill-queue .skill-source')?.textContent.includes('не удалось повторно проверить'))

  // A skills-only 403 clears trained levels, then separately rechecks the queue.
  // It must not hammer the server, and it must recover while remaining on the tab.
  skillsMode = 'denied'
  response = skillResponse(403)
  const recheckedQueue = page.waitForResponse(result => result.url().includes('/data/skillqueue?') && result.status() === 200)
  await page.clock.fastForward(30100); await response; await recheckedQueue
  await waitText('.skill-queue .skill-source', 'Изученные уровни неизвестны')
  assert.equal(await queued.first().locator('.skill-squares i.filled').count(), 0)
  assert.equal(await queued.first().locator('.skill-squares i.planned').count(), 1)
  assert.equal(await queued.nth(2).locator('.skill-squares i.planned').count(), 2)
  assert.equal(await queued.first().locator('.skill-level').getAttribute('aria-label'), 'Изученный уровень: неизвестен; цель очереди: 3 из 5')
  const afterRefusal = requests.filter(url => url.includes('/data/skills?')).length
  await page.waitForTimeout(250)
  assert.equal(requests.filter(url => url.includes('/data/skills?')).length, afterRefusal, 'skills refusal caused a request loop')
  skillsMode = 'ok'
  response = skillResponse(200)
  await page.clock.fastForward(30100); await response
  await page.waitForFunction(() => document.querySelector('.skill-queue-list .skill-entry .skill-squares')?.querySelectorAll('.filled').length === 2)

  // An absent snapshot is unknown, not a learned level zero.
  skillsMode = 'waiting'
  await tab('Навыки').click()
  await waitText('.pilot-empty', 'Данные ещё не получены')
  response = skillResponse(200)
  await tab('Очередь навыков').click(); await response
  await waitText('.skill-queue .skill-source', 'Изученные уровни неизвестны')
  assert.equal(await queued.first().locator('.skill-squares i.filled').count(), 0)
  skillsMode = 'ok'
  response = skillResponse(200)
  await page.clock.fastForward(30100); await response
  await page.waitForFunction(() => document.querySelector('.skill-queue-list .skill-entry .skill-squares')?.querySelectorAll('.filled').length === 2)

  // The profile can also revoke just the skills scope while queue access stays.
  const skillModule = categories.find(item => item.id === 'pilot_skills').modules.find(item => item.key === 'skills')
  skillModule.status = 'no_scope'
  await resumeScreen()
  await waitText('.skill-queue .skill-source', 'Изученные уровни неизвестны')
  await page.waitForTimeout(200)
  const withoutScope = requests.filter(url => url.includes('/data/skills?')).length
  await page.clock.fastForward(30100)
  await page.waitForTimeout(200)
  assert.equal(requests.filter(url => url.includes('/data/skills?')).length, withoutScope)
  assert.equal(await queued.first().locator('.skill-squares i.filled').count(), 0)
  skillModule.status = 'ok'
  await resumeScreen()
  await page.waitForFunction(() => document.querySelector('.skill-queue-list .skill-entry .skill-squares')?.querySelectorAll('.filled').length === 2)

  // A late skills response cannot restore another tab's or revoked data.
  skillsMode = 'ok'
  await tab('Навыки').click()
  await page.getByRole('navigation', { name: 'Группы навыков' }).waitFor()
  let releaseSkills, skillsStarted
  const skillsGate = new Promise(resolve => { releaseSkills = resolve })
  const skillsStartedPromise = new Promise(resolve => { skillsStarted = resolve })
  slowSkills = { gate: skillsGate, started: skillsStarted }
  await tab('Очередь навыков').click()
  await Promise.race([skillsStartedPromise, new Promise((_, reject) => setTimeout(() => reject(new Error('No pending skill read')), 5000))])
  await category('Личные финансы').click()
  slowSkills = null; skillsMode = 'denied'; releaseSkills()
  await waitText('.pilot-balance', '1.234.567,5 ISK')
  await category('Навыки и клоны').click()
  await tab('Очередь навыков').click()
  await waitText('.skill-queue .skill-source', 'Изученные уровни неизвестны')
  await page.waitForTimeout(300)
  assert.equal(await queued.first().locator('.skill-squares i.filled').count(), 0)
  skillsMode = 'ok'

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
    await waitText('.pilot-object', 'Ω Sample Ship')
    await checkWidth('ship')
    await category('Личные финансы').click()
    await tab('Журнал кошелька').click()
    await page.locator('#pilot-journal-filter').waitFor()
    await checkWidth('journal')
    await category('Личные активы').click()
    await tab('Чертежи').click()
    await waitText('.pilot-records', 'Original Blueprint')
    await checkWidth('blueprints')
    await tab('Компоненты SKINR').click()
    await waitText('.pilot-records', 'Plasmic Hepatizon')
    await checkWidth('SKINR')
    await category('Контакты и отношения').click()
    await waitText('.pilot-records', 'Caldari State')
    await checkWidth('standings')
    await category('Активность').click()
    await waitText('.pilot-records', 'Example Issuer - Example Recipient')
    await checkWidth('contracts')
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

  // A skills refusal can also mean the site's shared category was revoked.
  // A parent queue response prepared before that refusal must not reappear.
  locationRevalidation = null
  skillsMode = 'ok'
  await category('Навыки и клоны').click()
  await tab('Очередь навыков').click()
  await waitText('.skill-queue', 'Advanced Infomorph Psychology')
  await page.clock.fastForward(30100)
  await page.waitForFunction(() => document.querySelector('.skill-queue-list .skill-entry .skill-squares')?.querySelectorAll('.filled').length === 2)
  let releaseQueueStale, releaseQueueDenied, queueStaleStarted, queueDeniedStarted, releaseSkillRefusal
  const queueStaleGate = new Promise(resolve => { releaseQueueStale = resolve })
  const queueDeniedGate = new Promise(resolve => { releaseQueueDenied = resolve })
  const queueStaleStartedPromise = new Promise(resolve => { queueStaleStarted = resolve })
  const queueDeniedStartedPromise = new Promise(resolve => { queueDeniedStarted = resolve })
  queueRevalidation = { reads: 0, staleGate: queueStaleGate, deniedGate: queueDeniedGate,
    staleStarted: queueStaleStarted, deniedStarted: queueDeniedStarted }
  skillsMode = 'not-found'
  skillRefusalGate = new Promise(resolve => { releaseSkillRefusal = resolve })
  const skillDenied = skillResponse(404)
  await resumeScreen()
  await Promise.race([queueStaleStartedPromise, new Promise((_, reject) => setTimeout(() => reject(new Error('No pending queue revalidation')), 5000))])
  releaseSkillRefusal(); await skillDenied
  await page.locator('.skill-queue').waitFor({ state: 'hidden' })
  await Promise.race([queueDeniedStartedPromise, new Promise((_, reject) => setTimeout(() => reject(new Error('No parent queue access recheck')), 5000))])
  releaseQueueStale()
  await page.waitForTimeout(300)
  assert.equal(await page.locator('.pilot-content').getByText('Advanced Infomorph Psychology', { exact: false }).count(), 0)
  releaseQueueDenied()
  await waitText('.pilot-empty', 'Раздел недоступен')
  assert.equal(await page.locator('.pilot-content').getByText('Advanced Infomorph Psychology', { exact: false }).count(), 0)

  assert.deepEqual(errors, [])
  console.log('Synthetic pilot-page browser checks passed (money, blueprints, SKINR, standings, contracts, skills/queue scopes and races, history, location, filters, 320/1440px).')
} finally {
  await browser.close()
}
