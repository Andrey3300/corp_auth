// Synthetic UI checks only: no real EVE account or CCP traffic.
// Run against the Vite server with CHROMIUM_BIN pointing at local Chromium.
import assert from 'node:assert/strict'
import { chromium } from 'playwright-core'

const base = process.env.UI_BASE_URL || 'http://127.0.0.1:4173'
if (!process.env.CHROMIUM_BIN) throw new Error('Set CHROMIUM_BIN to local Chromium')
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_BIN, headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' })
page.setDefaultTimeout(8000)
await page.clock.install({ time: new Date('2026-12-07T12:00:00Z') })
const errors = []
page.on('pageerror', error => errors.push(error.message))
let mode = 'login', profileMode = 'current', walletReady = false, profileReads = 0
let savedRole = { id: 'director', name: 'Director', permissions: ['members'] }, assignment = null
const headers = { 'content-type': 'application/json; charset=utf-8', 'x-korpus-build': 'korpus-pilot-7' }
const reply = (route, value, status = 200) => route.fulfill({ status, headers, body: JSON.stringify(value) })
const pilot = { id: 80000001, name: 'Synthetic Applicant', corporation_name: 'External Corporation', owned: false, linked: true }
const waiting = () => [{ id: 'pilot_finance', label: 'Личные финансы', modules: [{ key: 'wallet', label: 'Баланс',
  status: walletReady ? 'ok' : 'waiting', last_success: walletReady ? 1760000000 : null, complete: walletReady, details: [] }] }]

await page.route('**/api/**', async route => {
  const req = route.request(), url = new URL(req.url()), path = url.pathname
  if (path === '/api/session') return reply(route, { mode: 'live', build: 'korpus-pilot-7', revision: 'korpus-pilot-7',
    sso_configured: true, pilot_data_enabled: true, pilot_disclosure: [{ id: 'pilot_finance', label: 'Личные финансы',
      description: 'Синтетическая категория', scopes: ['esi-wallet.read_character_wallet.v1'] }], corporate_scopes: [], authenticated: mode !== 'login',
    user: mode === 'login' ? null : { id: mode, name: 'Synthetic', is_admin: mode === 'admin', needs_mfa: false }, characters: [], csrf: 'test' })
  if (path === '/api/corporations') return reply(route, [])
  if (path.endsWith('/portrait')) return route.fulfill({ status: 404 })
  if (path === '/api/pilots/80000001') {
    profileReads += 1
    const legacy = profileMode === 'legacy', owner = profileMode === 'owner'
    return reply(route, { pilot: { ...pilot, owned: owner, site_identity_only: legacy }, enabled: true,
      worker_enabled: profileMode !== 'disabled', worker_error: profileMode === 'failure', categories: legacy ? [] : waiting(), access_type: owner ? 'owner' : legacy ? 'identity' : 'admin',
      authorized: owner, legacy_sharing: owner || legacy, sharing_state: owner ? 'ready' : null,
      authorization_diagnostic: legacy ? 'legacy_policy' : null })
  }
  if (path === '/api/pilots/80000001/data/wallet') return reply(route, { items: 777.25, status: 'ok', complete: true, last_success: 1760000000 })
  if (path === '/api/admin/users') return reply(route, [{ id: 'director-user', characters: [{ id: 80000002, name: 'Synthetic Director' }],
    assignments: assignment ? [{ id: 1, user_id: 'director-user', role_id: 'director', role_name: 'Director', corporation_id: null }] : [], grants: [] }])
  if (path === '/api/admin/roles' && req.method() === 'GET') return reply(route, [savedRole])
  if (path === '/api/admin/audit') return reply(route, [])
  if (path === '/api/admin/roles/director' && req.method() === 'PUT') {
    const body = req.postDataJSON()
    savedRole = { id: 'director', ...body }
    return reply(route, savedRole)
  }
  if (path === '/api/admin/assignments' && req.method() === 'POST') {
    assignment = req.postDataJSON()
    return reply(route, { ok: true })
  }
  return reply(route, { detail: `Unexpected synthetic path ${path}` }, 404)
})

try {
  await page.goto(base)
  await page.getByRole('heading', { name: 'Вход в КОРПУС' }).waitFor()
  await page.getByText('После согласия в CCP сбор начинается автоматически.', { exact: false }).waitFor()
  assert.equal(await page.getByText('остальные персонажи аккаунта автоматически не раскрываются', { exact: false }).count(), 1)
  assert.equal(await page.getByText('Superadmin после дополнительного подтверждения', { exact: false }).count(), 1)
  await page.setViewportSize({ width: 375, height: 812 })
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
  await page.setViewportSize({ width: 1440, height: 900 })

  mode = 'admin'
  await page.goto(`${base}/#pilot/80000001`)
  await page.reload()
  await page.locator('.pilot-summary').getByText('Superadmin').waitFor()
  await page.getByText('Фоновая загрузка выполняется постепенно', { exact: false }).waitFor()
  const before = profileReads
  walletReady = true
  await page.clock.fastForward(5100)
  await page.locator('.pilot-balance strong').waitFor()
  assert.ok(profileReads > before, 'waiting profile is refreshed locally without a 30-second delay')
  assert.match(await page.locator('.pilot-balance strong').textContent(), /777/)

  profileMode = 'legacy'
  await page.reload()
  await page.getByText('Согласие этого пилота получено по прежним условиям', { exact: false }).waitFor()
  await page.getByText('Личные разделы недоступны', { exact: false }).waitFor()
  assert.equal(await page.locator('.pilot-category-nav').count(), 0)

  profileMode = 'owner'; mode = 'owner'
  await page.reload()
  await page.getByText('Согласие получено по прежним условиям', { exact: false }).waitFor()
  assert.equal(await page.getByRole('button', { name: 'Повторить авторизацию CCP' }).count(), 1)
  assert.equal(await page.getByRole('button', { name: 'Разрешить личные данные' }).count(), 0)
  // Starting a new policy from the pilot's own page must disclose exactly the
  // same audience, retention and full CCP scopes as login and character link.
  const disclosure = page.locator('.scope-disclosure')
  assert.equal(await disclosure.count(), 1)
  await disclosure.getByText('Superadmin после дополнительного подтверждения', { exact: false }).waitFor()
  await disclosure.getByText('Личные снимки и накопленная история хранятся на сервере', { exact: false }).waitFor()
  await disclosure.getByText('Показать полный список запрашиваемых прав').click()
  await disclosure.getByText('esi-wallet.read_character_wallet.v1', { exact: true }).waitFor()

  profileMode = 'disabled'; mode = 'admin'
  await page.reload()
  await page.getByText('Фоновый сбор отключён на сервере', { exact: false }).waitFor()
  profileMode = 'failure'
  await page.reload()
  await page.getByText('Не удалось выполнить фоновую обработку', { exact: false }).waitFor()

  await page.goto(`${base}/#admin`)
  await page.getByRole('heading', { name: 'Доступ и роли', exact: true }).waitFor()
  assert.equal(await page.getByRole('option', { name: 'Вся группа + кандидаты (личные категории)' }).count(), 1)
  await page.getByRole('button', { name: 'Роли и разрешения' }).click()
  await page.getByRole('button', { name: 'Изменить', exact: true }).click()
  await page.getByRole('button', { name: 'Отметить все личные категории' }).click()
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('.toast')?.textContent.includes('Роль сохранена'))
  assert.deepEqual(savedRole.permissions.filter(p => p.startsWith('pilot_')).sort(),
    ['pilot_activity', 'pilot_assets', 'pilot_career', 'pilot_contacts', 'pilot_finance', 'pilot_location', 'pilot_mail', 'pilot_skills'])
  await page.getByRole('button', { name: 'Назначения' }).click()
  await page.getByRole('button', { name: 'Назначить', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('.toast')?.textContent.includes('Роль назначена'))
  assert.deepEqual(assignment, { user_id: 'director-user', role_id: 'director', corporation_id: null })
  assert.deepEqual(errors, [])
  console.log('Synthetic recruitment browser checks passed (disclosure, automatic status refresh, legacy grant, worker, Director role).')
} catch (error) {
  console.error('Visible synthetic page:', (await page.locator('body').innerText()).slice(0, 4000))
  throw error
} finally {
  await browser.close()
}
