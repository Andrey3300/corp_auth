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
let mode = 'login', profileMode = 'current', walletReady = false, profileReads = 0, profileError = false
let savedRole = { id: 'director', name: 'Director', permissions: ['members'] }, assignment = null, roleUpdates = 0
const reviewerRole = { id: 'reviewer', name: 'Reviewer', permissions: ['pilot_mail'] }
const headers = { 'content-type': 'application/json; charset=utf-8', 'x-korpus-build': 'korpus-pilot-8' }
const reply = (route, value, status = 200) => route.fulfill({ status, headers, body: JSON.stringify(value) })
const pilot = { id: 80000001, name: 'Synthetic Applicant', corporation_name: 'External Corporation', owned: false, linked: true }
const waiting = () => [{ id: 'pilot_finance', label: 'Личные финансы', modules: [{ key: 'wallet', label: 'Баланс',
  status: walletReady ? 'ok' : 'waiting', last_success: walletReady ? 1760000000 : null, complete: walletReady, details: [] }] }]

await page.route('**/api/**', async route => {
  const req = route.request(), url = new URL(req.url()), path = url.pathname
  if (path === '/api/session') return reply(route, { mode: 'live', build: 'korpus-pilot-8', revision: 'korpus-pilot-8',
    sso_configured: true, pilot_data_enabled: true, pilot_disclosure: [{ id: 'pilot_finance', label: 'Личные финансы',
      description: 'Синтетическая категория', scopes: ['esi-wallet.read_character_wallet.v1'] }], corporate_scopes: [], authenticated: mode !== 'login',
    user: mode === 'login' ? null : { id: mode, name: 'Synthetic', is_admin: mode === 'admin', needs_mfa: false }, characters: [], csrf: 'test' })
  if (path === '/api/corporations') return reply(route, [])
  if (path.endsWith('/portrait')) return route.fulfill({ status: 404 })
  if (path === '/api/pilots/80000001') {
    profileReads += 1
    if (profileError) return reply(route, { detail: 'Синтетическая ошибка соединения' }, 503)
    const legacy = profileMode === 'legacy', noConsent = profileMode === 'no-consent', owner = profileMode === 'owner'
    return reply(route, { pilot: { ...pilot, owned: owner, site_identity_only: legacy || noConsent }, enabled: profileMode !== 'feature-disabled',
      worker_enabled: profileMode !== 'disabled', worker_error: profileMode === 'failure', categories: legacy || noConsent ? [] : waiting(), access_type: owner ? 'owner' : legacy || noConsent ? 'identity' : 'admin',
      authorized: owner, legacy_sharing: owner || legacy, sharing_state: owner ? 'ready' : null,
      authorization_diagnostic: legacy ? 'legacy_policy' : noConsent ? 'no_consent' : null })
  }
  if (path === '/api/pilots/80000001/data/wallet') return reply(route, { items: 777.25, status: 'ok', complete: true, last_success: 1760000000 })
  if (path === '/api/admin/users') return reply(route, [{ id: 'director-user', characters: [{ id: 80000002, name: 'Synthetic Director' }],
    assignments: assignment ? [{ id: 1, user_id: 'director-user', role_id: 'director', role_name: 'Director', corporation_id: null }] : [], grants: [] }])
  if (path === '/api/admin/roles' && req.method() === 'GET') return reply(route, [savedRole, reviewerRole])
  if (path === '/api/admin/audit') return reply(route, [])
  if (path === '/api/admin/roles/director' && req.method() === 'PUT') {
    roleUpdates += 1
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
  // The category navigation and the selected data panel precede public ESI,
  // notices and all authorization controls; they are above the fold on desktop.
  const layout = await page.evaluate(() => {
    const summary = document.querySelector('.pilot-summary'), data = document.querySelector('.pilot-data-layout')
    const pub = document.querySelector('.pilot-public'), support = document.querySelector('.pilot-support')
    return { summaryBeforeData: !!(summary.compareDocumentPosition(data) & Node.DOCUMENT_POSITION_FOLLOWING),
      dataBeforePublic: !!(data.compareDocumentPosition(pub) & Node.DOCUMENT_POSITION_FOLLOWING),
      publicBeforeSupport: !!(pub.compareDocumentPosition(support) & Node.DOCUMENT_POSITION_FOLLOWING),
      navTop: document.querySelector('.pilot-category-nav').getBoundingClientRect().top, viewportHeight: innerHeight }
  })
  assert.equal(layout.summaryBeforeData && layout.dataBeforePublic && layout.publicBeforeSupport, true)
  assert.ok(layout.navTop < layout.viewportHeight, 'pilot categories should be visible without scrolling on desktop')
  await page.setViewportSize({ width: 375, height: 812 })
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
  await page.setViewportSize({ width: 1440, height: 900 })
  const before = profileReads
  walletReady = true
  await page.clock.fastForward(5100)
  await page.locator('.pilot-balance strong').waitFor()
  assert.ok(profileReads > before, 'waiting profile is refreshed locally without a 30-second delay')
  assert.match(await page.locator('.pilot-balance strong').textContent(), /777/)
  // A temporary profile error leaves the last snapshot visible but must make
  // the warning discoverable in the top summary even after the reordering.
  profileError = true
  await page.clock.fastForward(31000)
  await page.locator('.pilot-summary').getByText('Требует внимания').waitFor()
  await page.getByRole('button', { name: 'Предупреждения ↓' }).click()
  assert.equal(await page.evaluate(() => document.activeElement?.classList.contains('pilot-support')), true)
  await page.locator('.pilot-support').getByText('Показаны ранее полученные сведения', { exact: false }).waitFor()
  assert.equal(await page.locator('.pilot-balance strong').count(), 1)
  profileError = false

  profileMode = 'legacy'
  await page.reload()
  await page.getByText('Согласие этого пилота получено по прежним условиям', { exact: false }).waitFor()
  await page.getByText('Личные разделы недоступны', { exact: false }).waitFor()
  assert.equal(await page.locator('.pilot-category-nav').count(), 0)
  await page.locator('.pilot-summary').getByText('Требует внимания').waitFor()
  assert.equal(await page.evaluate(() => !!(document.querySelector('.pilot-empty').compareDocumentPosition(document.querySelector('.pilot-support')) & Node.DOCUMENT_POSITION_FOLLOWING)), true)

  profileMode = 'no-consent'
  await page.reload()
  await page.getByText('В КОРПУСЕ нет сохранённой личной авторизации этого пилота', { exact: false }).waitFor()

  profileMode = 'owner'; mode = 'owner'
  await page.reload()
  await page.getByText('Согласие получено по прежним условиям', { exact: false }).waitFor()
  assert.equal(await page.getByRole('button', { name: 'Повторить авторизацию CCP' }).count(), 1)
  assert.equal(await page.getByRole('button', { name: 'Разрешить личные данные' }).count(), 0)
  // Starting a new policy from the pilot's own page must disclose exactly the
  // same audience, retention and full CCP scopes as login and character link.
  const disclosure = page.locator('.scope-disclosure')
  assert.equal(await disclosure.count(), 1)
  assert.equal(await disclosure.evaluate(node => node.nextElementSibling?.classList.contains('pilot-actions')), true,
    'the privacy disclosure remains immediately before the reauthorization controls')
  await page.getByRole('button', { name: 'Предупреждения и управление ↓' }).click()
  assert.equal(await page.evaluate(() => document.activeElement?.classList.contains('pilot-support')), true)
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
  profileMode = 'feature-disabled'
  await page.reload()
  await page.getByText('Личные разделы ещё не включены', { exact: false }).waitFor()
  assert.equal(await page.locator('.pilot-category-nav').count(), 0)

  await page.goto(`${base}/#admin`)
  await page.getByRole('heading', { name: 'Доступ и роли', exact: true }).waitFor()
  assert.equal(await page.getByRole('option', { name: 'Вся группа + кандидаты (личные категории)' }).count(), 1)
  const summary = page.locator('.role-access-summary')
  await summary.getByText('нет прав на личные категории', { exact: false }).waitFor()
  await page.locator('.admin-form select').nth(1).selectOption('reviewer')
  await summary.getByText('личные категории: 1 из 8', { exact: false }).waitFor()
  await summary.getByText('Пилот · почта', { exact: false }).waitFor()
  await page.locator('.admin-form select').nth(1).selectOption('director')
  await page.getByRole('button', { name: 'Назначить', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('.toast')?.textContent.includes('Роль назначена'))
  assert.deepEqual(assignment, { user_id: 'director-user', role_id: 'director', corporation_id: null })
  const assignmentCard = page.locator('.assignment')
  await assignmentCard.getByText('Личные категории: нет', { exact: true }).waitFor()
  assert.deepEqual(savedRole.permissions, ['members'], 'assigning a role must not silently expand its permissions')
  await assignmentCard.getByRole('button', { name: 'Проверить разрешения роли' }).click()
  await page.getByRole('heading', { name: 'Изменить роль' }).waitFor()
  await page.getByRole('button', { name: 'Отметить все личные категории' }).click()
  let confirmText = ''
  page.once('dialog', async dialog => { confirmText = dialog.message(); await dialog.dismiss() })
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
  assert.match(confirmText, /все её назначения[\s\S]*кандидаты/)
  assert.equal(roleUpdates, 0, 'cancelling the confirmation must not update the role')
  assert.deepEqual(savedRole.permissions, ['members'])
  page.once('dialog', dialog => dialog.accept())
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('.toast')?.textContent.includes('Роль сохранена'))
  assert.equal(roleUpdates, 1)
  assert.deepEqual(savedRole.permissions.filter(p => p.startsWith('pilot_')).sort(),
    ['pilot_activity', 'pilot_assets', 'pilot_career', 'pilot_contacts', 'pilot_finance', 'pilot_location', 'pilot_mail', 'pilot_skills'])
  await page.getByRole('button', { name: 'Назначения' }).click()
  await summary.getByText('личные категории: 8 из 8', { exact: false }).waitFor()
  await assignmentCard.getByText('Личные категории: личные финансы', { exact: false }).waitFor()
  await assignmentCard.getByText('местоположение', { exact: false }).waitFor()
  for (const width of [320, 375, 768]) {
    await page.setViewportSize({ width, height: 812 })
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `no horizontal overflow in admin at ${width}px`)
  }
  assert.deepEqual(errors, [])
  console.log('Synthetic recruitment browser checks passed (layout, disclosure, worker, accessible warnings and Director roles).')
} catch (error) {
  console.error('Visible synthetic page:', (await page.locator('body').innerText()).slice(0, 4000))
  throw error
} finally {
  await browser.close()
}
