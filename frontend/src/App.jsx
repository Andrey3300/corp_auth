import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { watchScreenRefresh } from './autoRefresh'
import { compatibleApiResponse, compatibleSession, EXPECTED_BUILD, SERVER_MISMATCH } from './backendCompatibility'
import { snapshotCount, structureCounts } from './structureCounts'
import { MODULE_PERMISSIONS, initialWorkspace, isTemporaryReadError, reconcileWorkspace, restrictWorkspace, revokeWorkspace } from './workspaceData'
import { pilotHash, pilotIdFromHash } from './pilotRoutes'
import { rosterMatches } from './rosterSearch'
import PilotPage, { NamesProvider, RecordList, Value } from './PilotPage'
import { readableType, resolvedName } from './recordPresentation'
import { formatMoney } from './moneyPresentation'
import RosterDiagnostics from './RosterDiagnostics'
import CorporateExtraPage from './CorporateExtraPage'
import {
  Activity, AlertCircle, AlertTriangle, ArrowDownLeft, ArrowRight, ArrowUpRight,
  Bell, Boxes, Check, CheckCircle2, ChevronDown, ChevronRight, CircleHelp,
  Clock3, Database, ExternalLink, FileText, Fingerprint, Link2, LoaderCircle,
  LogOut, Menu, Plus, Radio, RefreshCw, Search, Settings2, Shield, ShieldCheck,
  Star, Trash2, Users, Wallet, X, LayoutDashboard, UserRound, SlidersHorizontal,
} from 'lucide-react'

const MODULE_NAMES = {
  members: 'Состав', contracts: 'Контракты', citadels: 'Цитадели Upwell', pos: 'POS',
  wallets: 'Балансы кошельков', journal: 'Журнал кошелька', transactions: 'Рыночные сделки',
}
const PERMISSION_NAMES = {
  members: 'Состав', contracts: 'Контракты', structures: 'Структуры', finance: 'Финансы',
  corp_personnel: 'Корпорация · кадры и роли', corp_assets: 'Корпорация · активы',
  corp_industry: 'Корпорация · производство и добыча', corp_market: 'Корпорация · рынок и акционеры',
  corp_diplomacy: 'Корпорация · контакты и репутация', corp_infrastructure: 'Корпорация · инфраструктура',
  corp_activity: 'Корпорация · проекты и бои',
  pilot_finance: 'Пилот · личные финансы', pilot_assets: 'Пилот · активы', pilot_mail: 'Пилот · почта',
  pilot_contacts: 'Пилот · контакты', pilot_skills: 'Пилот · навыки и клоны', pilot_activity: 'Пилот · активность',
  pilot_location: 'Пилот · местоположение', pilot_career: 'Пилот · карьера',
}
const EXTENDED_PERMISSIONS = Object.keys(PERMISSION_NAMES).filter(key => key.startsWith('corp_'))
const PILOT_PERMISSIONS = Object.keys(PERMISSION_NAMES).filter(key => key.startsWith('pilot_'))
const personalPermissions = role => (role?.permissions || []).filter(key => PILOT_PERMISSIONS.includes(key))
const PAGES = [
  { id: 'overview', label: 'Обзор', icon: LayoutDashboard },
  { id: 'members', label: 'Состав', icon: Users, permission: 'members' },
  { id: 'pilots', label: 'Пилоты', icon: UserRound },
  { id: 'contracts', label: 'Контракты', icon: FileText, permission: 'contracts' },
  { id: 'structures', label: 'Структуры', icon: Boxes, permission: 'structures' },
  { id: 'finance', label: 'Финансы', icon: Wallet, permission: 'finance' },
  { id: 'corporate-extra', label: 'Доп. разделы', icon: Boxes, anyPermission: EXTENDED_PERMISSIONS },
  { id: 'events', label: 'События', icon: Activity },
]
const AUX_PAGES = [
  { id: 'characters', label: 'Мои персонажи', icon: UserRound },
  { id: 'sources', label: 'Источники ESI', icon: Database, admin: true },
  { id: 'admin', label: 'Доступ и роли', icon: ShieldCheck, admin: true },
  { id: 'integrations', label: 'Интеграции', icon: Settings2, admin: true },
]
const ALL_PAGES = [...PAGES, ...AUX_PAGES]
const ACTIVE_CONTRACTS = new Set(['outstanding', 'in_progress'])
const TYPE_LABELS = { courier: 'Доставка', item_exchange: 'Обмен', auction: 'Аукцион', loan: 'Заём', unknown: 'Неизвестно' }
const CONTRACT_STATUS = { outstanding: 'Открыт', in_progress: 'В работе', finished: 'Завершён', finished_issuer: 'Завершён', finished_contractor: 'Завершён', cancelled: 'Отменён', deleted: 'Удалён', failed: 'Не выполнен', rejected: 'Отклонён', reversed: 'Возвращён' }
const STRUCTURE_STATUS = { shield_vulnerable: 'Щит уязвим', armor_vulnerable: 'Броня уязвима', hull_vulnerable: 'Корпус уязвим', shield_reinforce: 'Таймер щита', armor_reinforce: 'Таймер брони', hull_reinforce: 'Таймер корпуса', anchoring: 'Установка', unanchoring: 'Снятие', online: 'В сети', offline: 'Не в сети', onlining: 'Запуск', reinforced: 'Усиление' }

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status }
}

async function api(path, { method = 'GET', body, csrf, signal, onRefusal } = {}) {
  const headers = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (csrf) headers['X-CSRF-Token'] = csrf
  let response
  try {
    response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), credentials: 'same-origin', signal })
  } catch (err) {
    if (err?.name === 'AbortError' || signal?.aborted) throw err
    throw new ApiError('Не удалось связаться с сервером. Проверьте подключение.', 0)
  }
  // A stale server (or cached old API) must never supply data to this build.
  if (signal?.aborted) throw new DOMException('Запрос отменён', 'AbortError')
  if (!compatibleApiResponse(response)) {
    window.dispatchEvent(new Event('korpus:backend-mismatch'))
    throw new ApiError(SERVER_MISMATCH, 409)
  }
  // Respond to explicit access failures as soon as headers arrive; a slow or
  // interrupted error body must not leave the previous private data visible.
  if (!response.ok) {
    if (response.status === 401 && path !== '/api/auth/mfa') window.dispatchEvent(new Event('korpus:session-expired'))
    else if (!isTemporaryReadError({ status: response.status })) onRefusal?.(response.status)
  }
  let data = null
  try { data = await response.json() } catch (err) {
    if (err?.name === 'AbortError' || signal?.aborted) throw err
    if (response.ok && response.status !== 204) throw new ApiError('Сервер вернул некорректные данные.', 502)
  }
  // A response from an obsolete corporation/session must not change the UI.
  if (signal?.aborted) throw new DOMException('Запрос отменён', 'AbortError')
  if (!response.ok) {
    const detail = typeof data?.detail === 'string' ? data.detail : `Ошибка запроса (${response.status})`
    if (response.status === 403 && detail.includes('одноразовым кодом')) window.dispatchEvent(new Event('korpus:mfa-required'))
    throw new ApiError(detail, response.status)
  }
  return data
}

async function readLiveSession() {
  const data = await api('/api/session')
  if (!compatibleSession(data)) {
    window.dispatchEvent(new Event('korpus:backend-mismatch'))
    throw new ApiError(SERVER_MISMATCH, 409)
  }
  return data
}

function initials(name = '?') {
  return name.trim().split(/\s+/).slice(0, 2).map(x => x[0]).join('').toUpperCase() || '?'
}
function number(value, digits = 0) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return new Intl.NumberFormat('ru-RU', { maximumFractionDigits: digits }).format(Number(value))
}
function isk(value, compact = false) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  const n = Number(value)
  if (compact && Math.abs(n) >= 1e9) return `${number(n / 1e9, 2)} млрд`
  if (compact && Math.abs(n) >= 1e6) return `${number(n / 1e6, 1)} млн`
  return formatMoney(value)
}
function date(value, withTime = true) {
  if (!value) return '—'
  const d = typeof value === 'number' ? new Date(value * 1000) : new Date(value)
  if (Number.isNaN(d.getTime())) return '—'
  return new Intl.DateTimeFormat('ru-RU', { day: '2-digit', month: 'short', ...(withTime ? { hour: '2-digit', minute: '2-digit' } : { year: 'numeric' }) }).format(d).replace('.', '')
}
function exactTime(value) {
  if (!value) return '—'
  const d = new Date(value * 1000)
  if (Number.isNaN(d.getTime())) return '—'
  return new Intl.DateTimeFormat('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(d)
}
function relative(value) {
  if (!value) return 'нет обновлений'
  const d = typeof value === 'number' ? value * 1000 : new Date(value).getTime()
  if (!Number.isFinite(d)) return 'нет данных'
  const mins = Math.max(0, Math.floor((Date.now() - d) / 60000))
  if (mins < 1) return 'только что'
  if (mins < 60) return `${mins} мин. назад`
  const hours = Math.floor(mins / 60)
  if (hours < 24) return `${hours} ч. назад`
  return date(value)
}
function statusLabel(s) { return CONTRACT_STATUS[s] || s?.replaceAll('_', ' ') || 'Нет данных' }
function structureLabel(s) { return STRUCTURE_STATUS[s] || s?.replaceAll('_', ' ') || 'Нет данных' }
function contractTone(s) { return s === 'outstanding' ? 'gold' : s === 'in_progress' ? 'blue' : ['finished', 'finished_issuer', 'finished_contractor'].includes(s) ? 'green' : 'muted' }
function structureTone(s) { return s?.includes('reinforce') || s === 'reinforced' ? 'red' : s === 'offline' ? 'muted' : s ? 'green' : 'muted' }

function BrandMark({ size = 36 }) {
  return <svg width={size} height={size} viewBox="0 0 40 40" fill="none" aria-hidden="true">
    <path d="M20 2 36.5 11.5v17L20 38 3.5 28.5v-17L20 2Z" stroke="currentColor" strokeWidth="1.2"/>
    <path d="M11 25.5 19.8 9l9 16.5-4.4-2.4-4.6-8-4.5 8L11 25.5Z" fill="currentColor"/>
    <path d="M13.5 28.3 20 24l6.5 4.3L20 31l-6.5-2.7Z" fill="currentColor" opacity=".7"/>
  </svg>
}
function Avatar({ name, small = false, variant = 0 }) {
  return <span className={`avatar avatar-${Math.abs(variant) % 5} ${small ? 'avatar-small' : ''}`} aria-hidden="true">{initials(name)}</span>
}
function Badge({ children, tone = 'muted', dot = true }) {
  return <span className={`badge badge-${tone}`}>{dot && <span className="badge-dot"/>}{children}</span>
}
function IconBox({ icon: Icon, color = 'gold' }) { return <span className={`icon-box icon-${color}`}><Icon size={17} strokeWidth={1.6}/></span> }
function SectionHead({ eyebrow, title, subtitle, right }) {
  return <div className="section-head"><div>{eyebrow && <div className="eyebrow">{eyebrow}</div>}<h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>{right && <div className="section-actions">{right}</div>}</div>
}
function PanelHead({ icon: Icon, title, subtitle, action, onAction }) {
  return <div className="panel-head"><div className="panel-title-wrap">{Icon && <span className="panel-icon"><Icon size={16}/></span>}<div><h3>{title}</h3>{subtitle && <p>{subtitle}</p>}</div></div>{action && <button className="text-link" onClick={onAction}>{action}<ArrowRight size={14}/></button>}</div>
}
function Empty({ icon: Icon = Database, title = 'Пока нет данных', description, action }) {
  return <div className="empty-state"><span className="empty-icon"><Icon size={20}/></span><strong>{title}</strong>{description && <p>{description}</p>}{action}</div>
}
function DataState({ state, sourceName, compact = false, label }) {
  if (!state) return <div className={`data-state data-state-warning ${compact ? 'compact' : ''}`}><AlertCircle size={14}/><span>{label ? `${label}: ` : ''}нет подтверждённого состояния синхронизации.</span></div>
  const running = state.status === 'running'
  const ttl = ({ members: 3600, contracts: 900, citadels: 3600, pos: 3600, wallets: 900, journal: 3600, transactions: 3600 })[state.module] || 3600
  const stale = state.last_success && Date.now() / 1000 - state.last_success > ttl * 2
  const bad = ['error', 'no_source', 'partial'].includes(state.status) || (!running && stale)
  const error = ['error', 'no_source'].includes(state.status) && state.last_error
  const retry = ['error', 'no_source', 'partial'].includes(state.status) && state.next_allowed_at > Date.now() / 1000
  return <div className={`data-state ${bad ? 'data-state-warning' : ''} ${compact ? 'compact' : ''}`}>
    {bad ? <AlertTriangle size={14}/> : running ? <RefreshCw size={14}/> : <CheckCircle2 size={14}/>}
    <span>{label ? `${label}: ` : ''}{bad ? (state.last_error || (stale ? 'данные могли устареть' : 'данные могут быть неполными')) : running ? 'обновление…' : 'обновлено'}
      {error ? state.last_error_at ? ` · ошибка зафиксирована ${exactTime(state.last_error_at)} (время браузера)` : ' · время сохранённой ошибки неизвестно' : ''}
      {running && state.last_attempt_at ? ` · синхронизация начата ${exactTime(state.last_attempt_at)} (время браузера)` : ''}
      {state.last_success ? ` · последний снимок: ${relative(state.last_success)}` : ''}
      {state.source_character_id ? ` · источник последнего снимка: ${sourceName || `#${state.source_character_id}`}` : ''}
      {retry ? ` · следующая попытка не раньше ${exactTime(state.next_allowed_at)} (время браузера)` : ''}
    </span>
  </div>
}
function Modal({ title, children, onClose }) {
  useEffect(() => {
    const handle = e => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', handle)
    return () => window.removeEventListener('keydown', handle)
  }, [onClose])
  return <div className="modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
    <div className="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><div className="modal-top"><h2 id="modal-title">{title}</h2><button className="icon-button" aria-label="Закрыть" onClick={onClose}><X size={19}/></button></div>{children}</div>
  </div>
}

function CorporateDisclosure({ session }) {
  return <div className="scope-disclosure"><strong>Корпоративные разрешения — только чтение</strong><p>Запрашиваются состав, контракты, структуры, финансы{session.corporate_extended_enabled ? ' и дополнительные категории ниже' : ''}. Персонаж становится источником отдельно; фактические данные зависят от игровых ролей и ESI.</p>
    <details><summary>Показать все корпоративные права</summary><ul>{(session.corporate_disclosure || []).map(category => <li key={category.id}><strong>{category.label}</strong><span>{category.description}</span><code>{category.scopes.join(' · ')}</code></li>)}<li><strong>Полный корпоративный набор</strong><code>{(session.corporate_scopes || []).join(' · ')}</code></li></ul></details></div>
}
function ScopeDisclosure({ session }) {
  if (!session.pilot_data_enabled) return null
  return <div className="scope-disclosure"><strong>Запрашиваются личные данные: финансы, активы, почта, контакты, навыки, местоположение и активность.</strong><p>Их смогут видеть владелец, Superadmin после дополнительного подтверждения и пользователи с назначенными групповыми ролями и правом на соответствующую категорию — в том числе при проверке кандидата из другой корпорации. Роли, ограниченные корпорацией, действуют только при подтверждённой принадлежности.</p><p>После согласия в CCP сбор начинается автоматически. Каждый персонаж подтверждается отдельно; остальные персонажи аккаунта автоматически не раскрываются. В запрос также входят корпоративные разрешения; источником персонаж становится отдельно.</p><details><summary>Показать полный список запрашиваемых прав</summary><ul>{(session.pilot_disclosure || []).map(category => <li key={category.id}><strong>{category.label}</strong><span>{category.description}</span><code>{category.scopes.join(' · ')}</code></li>)}<li><strong>Корпоративные данные</strong><span>Состав, контракты, структуры и кошельки{session.corporate_extended_enabled ? ', а также дополнительные корпоративные категории' : ''} — только если этот персонаж отдельно подключён как источник.</span><code>{(session.corporate_scopes || []).join(' · ')}</code></li>{(session.corporate_disclosure || []).map(category => <li key={category.id}><strong>{category.label}</strong><span>{category.description}</span><code>{category.scopes.join(' · ')}</code></li>)}</ul></details><p className="scope-warning">Разрешения — только чтение. CCP попросит согласие на весь перечисленный набор либо отмену. Личные снимки и накопленная история хранятся на сервере до отвязки персонажа или явного удаления. Удаление из рабочей базы не удаляет резервные копии и не отзывает доступ в CCP.</p></div>
}

function LoginScreen({ session, startLogin, busy }) {
  return <div className="login-layout"><div className="login-art"><div className="login-brand"><BrandMark/><div><strong>КОРПУС</strong><small>КОРПОРАТИВНАЯ ПЛАТФОРМА</small></div></div><div className="login-art-copy"><span className="eyebrow">EVE ONLINE · CORPORATION PLATFORM</span><h1>Всё, что важно<br/>вашей корпорации.</h1><p>Один центр для пилотов, структур, контрактов и финансов.</p></div><span className="login-art-foot">01 / КОМАНДНЫЙ ЦЕНТР</span></div>
    <div className="login-content"><div className="login-card"><span className="eyebrow">ДОБРО ПОЖАЛОВАТЬ НА БОРТ</span><h1>Вход в КОРПУС</h1><p>Корпоративные данные EVE Online в одном месте. Без игровых действий — только просмотр.</p>
      <button className="button button-primary button-wide" onClick={() => startLogin(false)} disabled={busy || !session.sso_configured}><ExternalLink size={17}/> Войти через EVE Online</button><ScopeDisclosure session={session}/>{session.pilot_data_enabled && <button className="text-link center-link" onClick={() => startLogin(true)} disabled={busy || !session.sso_configured}>Войти только для идентификации, без новых разрешений</button>}<p className="login-hint"><ShieldCheck size={14}/> Пароль CCP вводится только на официальной странице EVE SSO.</p>
      <div className="login-footer">КОРПУС <span>READ-ONLY · {EXPECTED_BUILD}</span></div></div></div></div>
}
function MfaScreen({ session, onVerified, logout, notify }) {
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(e) {
    e.preventDefault(); setBusy(true)
    try { await api('/api/auth/mfa', { method: 'POST', body: { code }, csrf: session.csrf }); await onVerified() }
    catch (err) { notify(err.message, 'error') } finally { setBusy(false) }
  }
  return <div className="single-screen"><form className="mfa-card" onSubmit={submit}><BrandMark size={40}/><div className="eyebrow">ДОПОЛНИТЕЛЬНАЯ ЗАЩИТА</div><h1>Подтвердите вход</h1><p>Для доступа администратора введите одноразовый код из приложения-аутентификатора.</p><label htmlFor="mfa">Код подтверждения</label><input id="mfa" className="input mfa-input" inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={code} onChange={e => setCode(e.target.value.replace(/\D/g, ''))} placeholder="000000" autoFocus/><button className="button button-primary button-wide" disabled={busy || code.length !== 6}>Подтвердить</button><button className="text-link center-link" type="button" onClick={logout}>Выйти</button></form></div>
}

function Sidebar({ session, corp, corps, setCorp, view, navigate, logout, open, setOpen }) {
  const permissions = corp?.permissions || []
  const showPage = page => (!page.permission || permissions.includes(page.permission)) && (!page.anyPermission || page.anyPermission.some(p => permissions.includes(p))) && (!page.admin || session.user.is_admin)
  return <><div className={`sidebar-scrim ${open ? 'visible' : ''}`} onClick={() => setOpen(false)}/><aside className={`sidebar ${open ? 'sidebar-open' : ''}`}>
    <div className="brand"><BrandMark size={35}/><div className="brand-text"><strong>КОРПУС<span className="brand-period">.</span></strong><small>CORPORATION PLATFORM</small></div><button className="icon-button mobile-close" aria-label="Закрыть меню" onClick={() => setOpen(false)}><X size={18}/></button></div>
    <div className="corp-picker"><span className="sidebar-label">КОРПОРАЦИЯ</span><div className="corp-picker-inner"><span className="corp-emblem"><BrandMark size={22}/></span><div className="corp-picker-label"><strong>{corp?.name || 'Нет корпораций'}</strong><small>{corp?.ticker ? `[${corp.ticker}]` : 'Выберите источник'}</small></div><ChevronDown size={15}/><select aria-label="Выбрать корпорацию" value={corp?.id || ''} onChange={e => setCorp(Number(e.target.value))} disabled={!corps.length}>{!corps.length && <option value="">Нет корпораций</option>}{corps.map(c => <option key={c.id} value={c.id}>{c.name} [{c.ticker}]</option>)}</select></div></div>
    <div className="nav-scroll"><div className="sidebar-label nav-label">НАВИГАЦИЯ</div><nav aria-label="Основная навигация">{PAGES.filter(showPage).map(({ id, label, icon: Icon }) => <button key={id} className={`nav-item ${view === id ? 'nav-active' : ''}`} onClick={() => { navigate(id); setOpen(false) }}><Icon size={17} strokeWidth={1.65}/><span>{label}</span>{view === id && <span className="nav-active-mark"/>}</button>)}</nav>
      <div className="sidebar-label nav-label secondary-label">УПРАВЛЕНИЕ</div><nav aria-label="Управление">{AUX_PAGES.filter(showPage).map(({ id, label, icon: Icon }) => <button key={id} className={`nav-item ${view === id ? 'nav-active' : ''}`} onClick={() => { navigate(id); setOpen(false) }}><Icon size={17} strokeWidth={1.65}/><span>{label}</span>{view === id && <span className="nav-active-mark"/>}</button>)}</nav></div>
    <div className="sidebar-bottom"><div className="sidebar-mode"><span className="status-dot"/><span>ТОЛЬКО ЧТЕНИЕ ESI</span><span className="mode-code">V 0.1</span></div><div className="user-line"><button className="profile-button" onClick={() => { navigate('characters'); setOpen(false) }}><Avatar name={session.user.name} small/><span className="profile-copy"><strong>{session.user.name}</strong><small>{session.user.is_admin ? 'Superadmin' : 'Пилот'}</small></span></button><button className="icon-button logout-button" onClick={logout} title="Выйти" aria-label="Выйти"><LogOut size={16}/></button></div></div>
  </aside></>
}

function MetricCard({ icon: Icon, color, label, value, unit, detail, onClick, index }) {
  return <button className="metric-card" onClick={onClick}><div className="metric-top"><IconBox icon={Icon} color={color}/><span className="metric-index">0{index}</span></div><span className="metric-label">{label}</span><div className="metric-value">{value}<small>{unit}</small></div><div className="metric-foot"><span>{detail}</span><ArrowUpRight size={15}/></div></button>
}
function getSourceName(overview, state) { return overview?.sources?.find(s => s.id === state?.source_character_id)?.name }
function MemberRow({ item, index = 0, openPilot }) {
  const name = item.name || `Персонаж #${item.id}`
  const siteAlias = item.name_source === 'esi' && item.site_name && item.site_name !== item.name ? item.site_name : null
  return <a className="member-row" href={pilotHash(item.id)} onClick={e => {
    if (e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) { e.preventDefault(); openPilot(item.id) }
  }} aria-label={`Страница пилота ${name}`}><span className="member-name"><Avatar name={item.name || `#${item.id}`} small variant={index}/><span><strong>{name}</strong><small>{siteAlias ? `Имя на сайте: ${siteAlias}` : item.name_source === 'site' ? 'Имя из входа на сайт' : 'Пилот корпорации'}</small></span></span><span className="member-id mono" data-label="CHARACTER ID">{item.id}</span><span data-label="ПОДКЛЮЧЕНИЕ"><Badge tone={item.linked_to_site ? 'green' : 'muted'}>{item.linked_to_site ? 'Подключён' : 'Не подключён'}</Badge></span><ChevronRight className="row-chevron" size={15}/></a>
}
function ContractDetails({ corpId, contractId, type, csrf }) {
  const [kind, setKind] = useState('')
  const [offset, setOffset] = useState(0)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const request = useRef(null)
  useEffect(() => () => request.current?.abort(), [corpId, contractId])
  async function load(nextKind, nextOffset = 0) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setKind(nextKind); setOffset(nextOffset); setResult(null); setError(''); setLoading(true)
    try {
      const value = await api(`/api/corporations/${corpId}/contracts/${encodeURIComponent(String(contractId))}/${nextKind}?offset=${nextOffset}&limit=50`, {
        method: 'POST', csrf, signal: controller.signal, onRefusal: () => { if (!controller.signal.aborted) setResult(null) },
      })
      if (!controller.signal.aborted) setResult(value)
    } catch (err) { if (!controller.signal.aborted) { setResult(null); setError(err.message) } }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }
  return <div className="corporate-contract-details"><p className="pilot-note">Предметы и ставки запрашиваются только по кнопке для известного корпоративного контракта. Старые контракты могут быть недоступны в ESI.</p>
    <div className="pilot-detail-actions"><button type="button" disabled={loading} onClick={() => load('items')}>Предметы</button>{type === 'auction' && <button type="button" disabled={loading} onClick={() => load('bids')}>Ставки аукциона</button>}</div>
    {loading && <p className="pilot-note"><LoaderCircle className="spin" size={15}/> Загружаем подробности…</p>}
    {error && <p className="pilot-note" role="alert">{error}</p>}
    {!loading && result && <><p className="pilot-note">{result.status === 'ok' ? 'Получено' : 'Последняя копия'}: {date(result.last_success)}{result.last_error ? ` · ${result.last_error}` : ''}</p>
      {result.items === null ? <p className="pilot-note">Подробности недоступны.</p> : result.items.length ? <NamesProvider names={result.names}><RecordList items={result.items}/></NamesProvider> : <p className="pilot-note">В выборке записей нет.</p>}
      {Number.isInteger(result.total) && result.total > 50 && <div className="pilot-pagination"><button type="button" className="button button-secondary" disabled={offset === 0} onClick={() => load(kind, Math.max(0, offset - 50))}>Назад</button><span>{offset + 1}–{Math.min(offset + 50, result.total)} из {result.total}</span><button type="button" className="button button-secondary" disabled={offset + 50 >= result.total} onClick={() => load(kind, offset + 50)}>Дальше</button></div>}
    </>}
  </div>
}
function ContractRow({ item, corpId, csrf, names = {} }) {
  const [open, setOpen] = useState(false)
  const value = item.price ?? item.reward
  const title = item.title || `Контракт #${item.contract_id}`
  const fields = [
    ['ID контракта', `#${item.contract_id}`], ['Тип', TYPE_LABELS[item.type] || item.type],
    ['Статус', statusLabel(item.status)], ['Издатель', item.issuer_name || resolvedName('issuer_id', item.issuer_id, names) || (item.issuer_id ? `#${item.issuer_id}` : null)],
    ['Назначен', resolvedName('assignee_id', item.assignee_id, names) || (item.assignee_id ? `#${item.assignee_id}` : null)], ['Принят', resolvedName('acceptor_id', item.acceptor_id, names) || (item.acceptor_id ? `#${item.acceptor_id}` : null)],
    ['Создан', item.date_issued ? date(item.date_issued) : null], ['Истекает', item.date_expired ? date(item.date_expired) : null],
    ['Срок выполнения', item.days_to_complete != null ? `${item.days_to_complete} дн.` : null],
    ['Цена', item.price != null ? `${isk(item.price)} ISK` : null], ['Награда', item.reward != null ? `${isk(item.reward)} ISK` : null],
    ['Залог', item.collateral != null ? `${isk(item.collateral)} ISK` : null],
    ['Начальная локация', item.start_location_id ? `#${item.start_location_id}` : null],
    ['Конечная локация', item.end_location_id ? `#${item.end_location_id}` : null],
  ].filter(([, v]) => v != null && v !== '')
  return <><button type="button" className="contract-row" onClick={() => setOpen(true)} aria-label={`Карточка ${title}`}><span className="contract-main"><span className="contract-icon"><FileText size={15}/></span><span><strong>{title}</strong><small>#{item.contract_id} · {TYPE_LABELS[item.type] || item.type || 'Тип не указан'}</small></span></span><span className="contract-value" data-label="СУММА">{value !== undefined ? `${isk(value, true)} ISK` : '—'}<small>{item.price !== undefined ? 'цена' : item.reward !== undefined ? 'награда' : ''}</small></span><span data-label="СТАТУС"><Badge tone={contractTone(item.status)}>{statusLabel(item.status)}</Badge>{item._archived && <small className="archive-label">архив</small>}</span><span className="contract-date" data-label="СРОК">{date(item.date_expired, false)}</span></button>{open && <Modal title={title} onClose={() => setOpen(false)}><p className="modal-intro">Корпоративный контракт · {item._archived ? 'архивная запись, текущий статус в ESI не подтверждён' : 'последняя полученная запись ESI'}</p><dl className="detail-list">{fields.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl><ContractDetails corpId={corpId} contractId={item.contract_id} type={item.type} csrf={csrf}/></Modal>}</>
}
function StructureItem({ item, isPos = false }) {
  const fuel = isPos ? (Array.isArray(item.fuels) ? item.fuels : []) : null
  const timer = item.state_timer_end || item.unanchors_at
  return <div className="structure-item"><span className={`structure-symbol ${isPos ? 'structure-pos' : ''}`}><Boxes size={17}/></span><div className="structure-copy"><strong>{item.name || item.type_name || `${isPos ? 'POS' : 'Структура'} #${item.starbase_id || item.structure_id}`}</strong><small>{item.type_name && item.name ? `${item.type_name} · ` : ''}{item.system_name || (item.system_id ? `Система #${item.system_id}` : 'Система не указана')} · {isPos ? 'POS' : 'UPWELL'}</small><span className="structure-meta">{isPos ? (fuel.length ? `Топливо: ${fuel.map(f => `${number(f.quantity)} ${f.name || `#${f.type_id}`}`).join(', ')}` : 'Количество топлива не получено') : item.fuel_expires ? `Топливо до ${date(item.fuel_expires, false)}` : 'Срок топлива не указан'}{timer ? ` · таймер до ${date(timer)}` : ''}</span>{!isPos && Array.isArray(item.services) && item.services.length > 0 && <span className="structure-meta">Сервисы: {item.services.map(s => `${s.name || 'сервис'} (${s.state || 'статус не указан'})`).join(', ')}</span>}</div><Badge tone={structureTone(item.state)}>{structureLabel(item.state)}</Badge></div>
}
function EventRow({ event }) {
  const Icon = event.module === 'members' ? Users : event.module === 'contracts' ? FileText : Boxes
  return <div className="event-row"><span className="event-icon"><Icon size={14}/></span><span className="event-copy"><strong>{event.description}</strong><small>{MODULE_NAMES[event.module] || event.module} · {relative(event.created_at)}</small></span><span className="event-time">{date(event.created_at)}</span></div>
}

function Overview({ corp, overview, datasets, events, navigate, openPilot, csrf, refreshing }) {
  if (!overview) return <div className="loading-panel"><LoaderCircle className="spin" size={22}/> Загружаем данные корпорации…</div>
  const states = Object.fromEntries(overview.states.map(s => [s.module, s]))
  const has = p => corp.permissions.includes(p)
  const members = datasets.members?.items || []
  const contracts = datasets.contracts?.items || []
  const citadels = datasets.citadels?.items || []
  const pos = datasets.pos?.items || []
  const sortedMembers = [...members].sort((a, b) => (a.name || '').localeCompare(b.name || ''))
  const sortedContracts = [...contracts].sort((a, b) => (b.date_issued || '').localeCompare(a.date_issued || ''))
  const active = contracts.filter(c => !c._archived && ACTIVE_CONTRACTS.has(c.status)).length
  const known = module => Boolean(states[module]?.last_success)
  const upwellCount = snapshotCount(states.citadels, overview.counts.citadels)
  const posCount = snapshotCount(states.pos, overview.counts.pos)
  const structuresKnown = upwellCount !== null && posCount !== null
  const metrics = [
    has('members') && { icon: Users, color: 'blue', label: 'Состав корпорации', value: known('members') ? number(overview.counts.members) : '—', detail: known('members') ? `${number(overview.linked_members)} подключено к сайту` : 'Нет данных ESI', to: 'members' },
    has('contracts') && { icon: FileText, color: 'gold', label: 'Контракты', value: known('contracts') ? number(overview.counts.contracts) : '—', detail: known('contracts') ? `${number(active)} открыто или в работе` : 'Нет данных ESI', to: 'contracts' },
    has('structures') && { icon: Boxes, color: 'purple', label: 'Структуры', value: structuresKnown ? number(upwellCount + posCount) : '—', detail: structuresKnown ? `${number(upwellCount)} Upwell · ${number(posCount)} POS` : 'Данные могут быть неполными', to: 'structures' },
    has('finance') && { icon: Wallet, color: 'green', label: 'Кошельки корпорации', value: overview.wallet_total !== null ? isk(overview.wallet_total, true) : '—', unit: overview.wallet_total !== null ? 'ISK' : '', detail: known('wallets') ? 'Баланс подразделений' : 'Нет данных ESI', to: 'finance' },
  ].filter(Boolean)
  return <>
    <div className="hero"><div className="hero-copy"><div className="hero-kicker"><span className="tiny-cross">✦</span> КОМАНДНЫЙ ЦЕНТР <span className="hero-divider"/> EVE ONLINE</div><h1>Всё важное.<br/><em>В одном месте.</em></h1><p>Состав, контракты, структуры и финансы вашей корпорации — под контролем.</p>{has('members') && <button className="hero-link" onClick={() => navigate('members')}>Перейти к составу <ArrowRight size={14}/></button>}</div><div className="hero-coordinates"><span>КОРПОРАЦИЯ / {corp.ticker || 'EVE'}</span><b>01 <i>/ 04</i></b></div><span className="hero-bottom-label">КОРПОРАТИВНАЯ ГРУППА <span>●</span> {corp.name.toUpperCase()}</span></div>
    <div className="block-heading"><div><span className="eyebrow">ВАША КОРПОРАЦИЯ</span><h2>Сводка</h2></div><div className="heading-note"><span className="status-dot"/> По данным ESI</div></div>
    <div className="metrics-grid">{metrics.map((m, i) => <MetricCard key={m.to} {...m} index={i + 1} onClick={() => navigate(m.to)}/>)}</div>
    <div className="dashboard-grid"><div className="dashboard-left">
      {has('members') && <section className="panel"><PanelHead icon={Users} title="Состав корпорации" subtitle="Участники по данным ESI" action="Весь состав" onAction={() => navigate('members')}/><DataState state={states.members} sourceName={getSourceName(overview, states.members)} compact/>{sortedMembers.length ? <><div className="table-labels members-labels"><span>ПИЛОТ</span><span>CHARACTER ID</span><span>НА САЙТЕ</span><span/></div>{sortedMembers.slice(0, 5).map((m, i) => <MemberRow item={m} index={i} key={m.id} openPilot={openPilot}/>)}</> : <Empty title={!datasets.members ? (refreshing ? 'Загружаем состав…' : 'Состав недоступен') : known('members') ? 'В списке нет участников' : 'Состав ещё не загружен'} description="Подключённые к сайту персонажи и полный состав — разные списки."/>}</section>}
      {has('contracts') && <section className="panel"><PanelHead icon={FileText} title="Корпоративные контракты" subtitle="Последние доступные записи" action="Все контракты" onAction={() => navigate('contracts')}/><DataState state={states.contracts} sourceName={getSourceName(overview, states.contracts)} compact/>{sortedContracts.length ? <div>{sortedContracts.slice(0, 4).map(c => <ContractRow item={c} key={c.contract_id} corpId={corp.id} csrf={csrf} names={datasets.contracts?.names}/>)}</div> : <Empty title={!datasets.contracts ? (refreshing ? 'Загружаем контракты…' : 'Контракты недоступны') : known('contracts') ? 'Контрактов не найдено' : 'Контракты ещё не загружены'} description="Личные контракты в этом разделе не отображаются."/>}</section>}
    </div><div className="dashboard-right">
      {has('structures') && <section className="panel"><PanelHead icon={Boxes} title="Структуры" subtitle="Цитадели и POS" action="Подробнее" onAction={() => navigate('structures')}/><DataState label="Upwell" state={states.citadels} sourceName={getSourceName(overview, states.citadels)} compact/><DataState label="POS" state={states.pos} sourceName={getSourceName(overview, states.pos)} compact/><div className="structure-overview">{[...citadels.map(item => ({ item, isPos: false })), ...pos.map(item => ({ item, isPos: true }))].slice(0, 3).map(({ item, isPos }) => <StructureItem item={item} isPos={isPos} key={item.structure_id || item.starbase_id}/>)}{!citadels.length && !pos.length && <Empty title={structuresKnown && upwellCount === 0 && posCount === 0 ? 'В последнем снимке структур нет' : 'Данные о структурах не полностью загружены'} description="Состояние последней синхронизации показано выше."/>}</div><div className="panel-bottom-line"><span>UPWELL / POS</span><span>{number(upwellCount)} / {number(posCount)}</span></div></section>}
      <section className="panel"><PanelHead icon={Activity} title="Лента событий" subtitle="Изменения в корпорации" action="Все" onAction={() => navigate('events')}/>{events === null ? <Empty title={refreshing ? 'Загружаем события…' : 'Лента событий недоступна'} description={refreshing ? '' : 'Не удалось загрузить события с сервера сайта.'}/> : events.length ? events.slice(0, 4).map(e => <EventRow key={e.id} event={e}/>) : <Empty title="Новых событий нет" description="События появятся после обнаружения изменений."/>}<div className="event-note"><span className="status-dot"/> Уведомления зависят от интервалов ESI</div></section>
    </div></div>
  </>
}

function Members({ data, overview, openPilot, corpId, isAdmin, screenRevision }) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [visible, setVisible] = useState(30)
  const all = data?.items || []
  const items = useMemo(() => [...all].filter(m => rosterMatches(m, query) && (filter === 'all' || (filter === 'linked' ? m.linked_to_site : !m.linked_to_site))).sort((a, b) => (a.name || String(a.id)).localeCompare(b.name || String(b.id))), [all, query, filter])
  const linked = all.filter(m => m.linked_to_site).length
  return <><SectionHead eyebrow="КОРПОРАТИВНЫЕ ДАННЫЕ / 01" title="Состав корпорации" subtitle="Последний полученный список участников ESI и его связь с платформой."/>
    <div className="page-stat-strip"><div><span>ВСЕГО В СОСТАВЕ</span><strong>{data?.state?.last_success ? number(all.length) : '—'}</strong></div><div><span>ПОДКЛЮЧЕНО К САЙТУ</span><strong>{data?.state?.last_success ? number(linked) : '—'}</strong></div><div><span>БЕЗ ПОДКЛЮЧЕНИЯ</span><strong>{data?.state?.last_success ? number(all.length - linked) : '—'}</strong></div></div>
    <section className="panel page-panel"><PanelHead icon={Users} title="Пилоты корпорации" subtitle="Связь с сайтом не означает доступ к личным данным"/>
      <DataState state={data?.state} sourceName={getSourceName(overview, data?.state)}/>
      {data?.unresolved_names > 0 && <div className="roster-name-warning"><AlertCircle size={15}/> У {number(data.unresolved_names)} участников не получено имя; их можно найти по Character ID.</div>}
      <div className="filters"><label className="search-field"><Search size={16}/><span className="sr-only">Поиск пилота</span><input placeholder="Поиск по имени или ID" maxLength={100} value={query} onChange={e => { setQuery(e.target.value); setVisible(30) }}/></label><label className="select-field"><SlidersHorizontal size={15}/><span className="sr-only">Статус подключения</span><select value={filter} onChange={e => { setFilter(e.target.value); setVisible(30) }}><option value="all">Все пилоты</option><option value="linked">Подключённые</option><option value="unlinked">Не подключённые</option></select><ChevronDown size={14}/></label><span className="filter-count">В снимке найдено: {items.length}</span></div>
      {items.length ? <><div className="table-labels members-labels"><span>ПИЛОТ</span><span>CHARACTER ID</span><span>НА САЙТЕ</span><span/></div>{items.slice(0, visible).map((m, i) => <MemberRow item={m} key={m.id} index={i} openPilot={openPilot}/>)}{visible < items.length && <button className="show-more" onClick={() => setVisible(v => v + 30)}>Показать ещё <ChevronDown size={15}/></button>}</> : <Empty icon={Users} title={all.length ? 'В снимке ничего не найдено' : data?.state?.last_success ? 'В составе нет участников' : 'Состав ещё не загружен'} description={all.length ? 'Попробуйте изменить запрос или фильтр. Список сайта и снимок ESI могут отличаться.' : 'Нужен персонаж-источник с доступом к составу корпорации.'}/>}
      {isAdmin && <RosterDiagnostics key={`${corpId}:${query}`} api={api} corpId={corpId} query={query} openPilot={openPilot} screenRevision={screenRevision}/>}
    </section></>
}

function Contracts({ data, overview, corpId, csrf }) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [type, setType] = useState('all')
  const [visible, setVisible] = useState(30)
  const all = data?.items || []
  const snapshotCount = data?.state?.last_snapshot_count
  const archivedCount = all.filter(c => c._archived).length
  const items = useMemo(() => [...all].filter(c => `${c.contract_id} ${c.title || ''} ${c.issuer_name || ''} ${c.issuer_id || ''} ${c.assignee_id || ''} ${c.acceptor_id || ''}`.toLowerCase().includes(query.toLowerCase().trim()) && (type === 'all' || c.type === type) && (filter === 'all' || (filter === 'active' ? ACTIVE_CONTRACTS.has(c.status) && !c._archived : filter === 'archive' ? c._archived : c.status === filter))).sort((a, b) => (b.date_issued || '').localeCompare(a.date_issued || '')), [all, query, filter, type])
  return <><SectionHead eyebrow="КОРПОРАТИВНЫЕ ДАННЫЕ / 02" title="Контракты" subtitle="Контракты корпорации; личные контракты здесь не смешиваются."/><div className="inline-notice"><CircleHelp size={17}/><span>ESI обычно возвращает контракты за последние 30 дней и находящиеся в работе. Более старые записи сохраняются только после их загрузки.</span></div><section className="panel page-panel"><PanelHead icon={FileText} title="Корпоративные контракты" subtitle="Просмотр без изменения в игре"/><DataState state={data?.state} sourceName={getSourceName(overview, data?.state)}/>{data?.state?.last_success && <p className="snapshot-note">{Number.isInteger(snapshotCount) ? <>Последняя принятая выборка ESI: <strong>{number(snapshotCount)}</strong></> : 'Количество в последней выборке пока неизвестно; появится после следующей успешной синхронизации.'} <span>· Сохранено на сайте: <strong>{number(all.length)}</strong>, из них в архиве: <strong>{number(archivedCount)}</strong></span></p>}<div className="filters"><label className="search-field"><Search size={16}/><span className="sr-only">Поиск контракта</span><input placeholder="Название, ID или издатель" value={query} onChange={e => { setQuery(e.target.value); setVisible(30) }}/></label><label className="select-field"><SlidersHorizontal size={15}/><span className="sr-only">Фильтр контрактов</span><select value={filter} onChange={e => { setFilter(e.target.value); setVisible(30) }}><option value="all">Все контракты</option><option value="active">Активные</option><option value="outstanding">Открытые</option><option value="in_progress">В работе</option><option value="archive">Архив</option></select><ChevronDown size={14}/></label><label className="select-field"><span className="sr-only">Тип контракта</span><select value={type} onChange={e => { setType(e.target.value); setVisible(30) }}><option value="all">Все типы</option><option value="courier">Доставка</option><option value="item_exchange">Обмен</option><option value="auction">Аукцион</option><option value="loan">Заём</option></select><ChevronDown size={14}/></label><span className="filter-count">Найдено: {items.length}</span></div>{items.length ? <><div className="table-labels contracts-labels"><span>КОНТРАКТ</span><span>СУММА</span><span>СТАТУС</span><span>ИСТЕКАЕТ</span></div>{items.slice(0, visible).map(c => <ContractRow key={c.contract_id} item={c} corpId={corpId} csrf={csrf} names={data?.names}/>)}{visible < items.length && <button className="show-more" onClick={() => setVisible(v => v + 30)}>Показать ещё <ChevronDown size={15}/></button>}</> : <Empty icon={FileText} title={all.length ? 'Ничего не найдено' : 'Нет сохранённых контрактов'} description={all.length ? 'Попробуйте изменить фильтры.' : data?.state?.last_success ? 'Проверьте, что контракт относится к корпорации и доступен через ESI. Старые записи сохраняются, только если были загружены раньше.' : 'Подключите источник ESI или дождитесь синхронизации.'}/>}</section></>
}

function Structures({ datasets, overview }) {
  const [filter, setFilter] = useState('all')
  const cit = datasets.citadels?.items || []
  const pos = datasets.pos?.items || []
  const states = [datasets.citadels?.state, datasets.pos?.state]
  const counts = structureCounts(datasets.citadels, datasets.pos)
  return <><SectionHead eyebrow="КОРПОРАТИВНЫЕ ДАННЫЕ / 03" title="Структуры" subtitle="Корпоративные Upwell-структуры и POS в одном разделе."/><div className="inline-notice"><CircleHelp size={17}/><span>Для Upwell отображается срок работы топлива, если он доступен через ESI. Это не количество блоков. Skyhooks и Sovereignty Hubs доступны отдельно в расширенных разделах при включении и наличии прав.</span></div><section className="panel page-panel"><PanelHead icon={Boxes} title="Инфраструктура" subtitle="Только просмотр · управление в игре недоступно"/><div className="two-states"><DataState label="Upwell" state={states[0]} sourceName={getSourceName(overview, states[0])}/><DataState label="POS" state={states[1]} sourceName={getSourceName(overview, states[1])}/></div><div className="tabs"><button className={filter === 'all' ? 'active' : ''} onClick={() => setFilter('all')}>Все <span>{number(counts.total)}</span></button><button className={filter === 'citadels' ? 'active' : ''} onClick={() => setFilter('citadels')}>Upwell <span>{number(counts.upwell)}</span></button><button className={filter === 'pos' ? 'active' : ''} onClick={() => setFilter('pos')}>POS <span>{number(counts.pos)}</span></button></div>{(filter === 'all' || filter === 'citadels') && (cit.length ? <div className="structure-list"><div className="list-heading">ЦИТАДЕЛИ И UPWELL</div>{cit.map(item => <StructureItem item={item} key={item.structure_id}/>)}</div> : <Empty icon={Boxes} title={counts.upwell === 0 ? 'В последнем снимке Upwell не найдено' : 'Данные Upwell ещё не загружены'} description={counts.upwell === 0 ? 'Это результат последней успешной загрузки; он мог устареть.' : 'Полный снимок ESI ещё не получен или недоступен. Проверьте состояние выше.'}/>)}{(filter === 'all' || filter === 'pos') && (pos.length ? <div className="structure-list"><div className="list-heading">ЗВЁЗДНЫЕ БАЗЫ · POS</div>{pos.map(item => <StructureItem item={item} isPos key={item.starbase_id}/>)}</div> : <Empty icon={Radio} title={counts.pos === 0 ? 'В последнем снимке POS не найдено' : 'Данные POS ещё не загружены'} description={counts.pos === 0 ? 'Это результат последней успешной загрузки; он мог устареть.' : 'Полный снимок ESI ещё не получен или недоступен. Проверьте состояние выше.'}/>)}</section></>
}

function Finance({ datasets, overview, refreshing }) {
  const [tab, setTab] = useState('wallets')
  const [division, setDivision] = useState('all')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [direction, setDirection] = useState('all')
  const [visible, setVisible] = useState(30)
  const data = datasets[tab]
  const all = data?.items || []
  const items = [...all].filter(x => {
    if (division !== 'all' && String(x.division) !== division) return false
    if (tab !== 'wallets' && ((fromDate && (!x.date || x.date.slice(0,10) < fromDate)) || (toDate && (!x.date || x.date.slice(0,10) > toDate)))) return false
    if (tab === 'journal' && direction !== 'all' && (typeof x.amount !== 'number' || (direction === 'income' ? x.amount <= 0 : x.amount >= 0))) return false
    return true
  }).sort((a, b) => tab === 'wallets' ? a.division - b.division : (b.date || '').localeCompare(a.date || ''))
  const amounts = items.filter(x => typeof x.amount === 'number').map(x => x.amount)
  const income = amounts.filter(x => x > 0).reduce((sum, x) => sum + x, 0)
  const expense = amounts.filter(x => x < 0).reduce((sum, x) => sum - x, 0)
  const resetVisible = setter => e => { setter(e.target.value); setVisible(30) }
  return <><SectionHead eyebrow="КОРПОРАТИВНЫЕ ДАННЫЕ / 04" title="Финансы" subtitle="Балансы, журнал кошелька и рыночные сделки корпорации."/><div className="inline-notice"><CircleHelp size={17}/><span>Журнал и рыночные сделки — разные представления операций; их нельзя складывать. История ESI ограничена, старые данные накапливаются при работе сервиса.</span></div><section className="panel page-panel"><PanelHead icon={Wallet} title="Корпоративные финансы" subtitle="Только для чтения · ISK"/><div className="tabs">{[['wallets','Кошельки'], ['journal','Журнал'], ['transactions','Сделки']].map(([id, label]) => <button key={id} className={tab === id ? 'active' : ''} onClick={() => { setTab(id); setVisible(30) }}>{label}</button>)}</div><DataState state={data?.state} sourceName={getSourceName(overview, data?.state)}/><div className="filters"><label className="select-field"><SlidersHorizontal size={15}/><span className="sr-only">Подразделение кошелька</span><select value={division} onChange={resetVisible(setDivision)}><option value="all">Все подразделения</option>{[1,2,3,4,5,6,7].map(i => <option value={i} key={i}>Подразделение {i}</option>)}</select><ChevronDown size={14}/></label>{tab !== 'wallets' && <><label className="date-filter">С <input aria-label="С даты UTC" type="date" value={fromDate} onChange={resetVisible(setFromDate)}/></label><label className="date-filter">По <input aria-label="По дату UTC" type="date" value={toDate} onChange={resetVisible(setToDate)}/></label></>}{tab === 'journal' && <label className="select-field"><span className="sr-only">Тип операции</span><select value={direction} onChange={resetVisible(setDirection)}><option value="all">Все операции</option><option value="income">Поступления</option><option value="expense">Расходы</option></select><ChevronDown size={14}/></label>}<span className="filter-count">Записей: {data ? items.length : '—'}</span></div>{tab === 'journal' && <div className="journal-summary"><div><span>ПОСТУПЛЕНИЯ</span><strong>{amounts.length ? `+${isk(income, true)} ISK` : '—'}</strong></div><div><span>РАСХОДЫ</span><strong>{amounts.length ? `−${isk(expense, true)} ISK` : '—'}</strong></div><p>По отфильтрованным загруженным записям журнала; история может быть неполной. Включая внутренние переводы.</p></div>}{!data && refreshing ? <div className="loading-panel"><LoaderCircle className="spin" size={20}/> Загружаем сохранённые данные…</div> : items.length ? <>{tab === 'wallets' ? <div className="wallet-grid">{items.map(w => <div className="wallet-card" key={w.division}><IconBox icon={Wallet} color="green"/><div><span>ПОДРАЗДЕЛЕНИЕ {w.division}</span><strong>{isk(w.balance)} <small>ISK</small></strong></div></div>)}</div> : <NamesProvider names={data?.names}>{items.slice(0, visible).map(item => <details className="finance-entry" key={`${item.division}-${item.id || item.transaction_id}`}><summary className="finance-row"><span className={`finance-icon ${(item.amount ?? (item.is_buy ? -1 : 1)) < 0 ? 'negative' : 'positive'}`}>{(item.amount ?? (item.is_buy ? -1 : 1)) < 0 ? <ArrowUpRight size={16}/> : <ArrowDownLeft size={16}/>}</span><span className="finance-copy"><strong>{tab === 'journal' ? (item.description?.trim() && item.description.trim() !== '-' ? item.description : readableType(item.ref_type) || 'Операция') : `${item.is_buy ? 'Покупка' : 'Продажа'} · ${item.type_name || resolvedName('type_id', item.type_id, data?.names) || `Тип #${item.type_id}`}`}</strong><small>Подразделение {item.division} · {date(item.date)}</small></span><span className="finance-amount">{tab === 'journal' ? (item.amount === undefined ? '—' : `${item.amount > 0 ? '+' : ''}${isk(item.amount)} ISK`) : `${number(item.quantity)} × ${isk(item.unit_price)} ISK`}</span><ChevronDown className="finance-chevron" size={16}/></summary><div className="finance-detail"><Value value={item}/></div></details>)}</NamesProvider>}{visible < items.length && tab !== 'wallets' && <button className="show-more" onClick={() => setVisible(v => v + 30)}>Показать ещё <ChevronDown size={15}/></button>}</> : <Empty icon={Wallet} title="Нет данных для отображения" description="Проверьте разрешения источника, фильтры и состояние синхронизации."/>}</section></>
}

function Events({ events }) {
  return <><SectionHead eyebrow="МОНИТОРИНГ" title="Лента событий" subtitle="Изменения, обнаруженные во время синхронизации."/><div className="inline-notice"><CircleHelp size={17}/><span>События появляются после следующего успешного опроса ESI, а не мгновенно. Начальная загрузка используется как исходное состояние.</span></div><section className="panel page-panel"><PanelHead icon={Activity} title="Последние события" subtitle="До 100 последних событий"/>{events.length ? events.map(e => <div key={e.id}><EventRow event={e}/><div className="delivery-label">Discord: {({ sent: 'отправлено', pending: 'в очереди', sending: 'отправляется', failed: 'ошибка', uncertain: 'доставка не подтверждена', not_configured: 'не настроен' })[e.delivery_state] || e.delivery_state}{e.delivery_error ? ` · ${e.delivery_error}` : ''}</div></div>) : <Empty icon={Activity} title="Событий пока нет" description="Здесь будут изменения состава, контрактов и состояний структур."/>}</section></>
}

function Characters({ session, refreshSession, notify, startAuth, openSource, openPilot, busy }) {
  async function primary(id) {
    try { await api(`/api/me/characters/${id}/primary`, { method: 'POST', csrf: session.csrf }); await refreshSession(); notify('Основной персонаж изменён') } catch (err) { notify(err.message, 'error') }
  }
  async function unlink(c) {
    if (!window.confirm(`Отвязать ${c.name}? Личные снимки, архив и токен источника будут удалены из рабочей базы. Резервные копии и доступ в CCP управляются отдельно.${session.characters.length === 1 ? ' Это последний персонаж: аккаунт сайта будет удалён и вход завершится.' : ''}`)) return
    try { await api(`/api/me/characters/${c.id}`, { method: 'DELETE', csrf: session.csrf }); await refreshSession(); notify(`${c.name} отвязан`) } catch (err) { notify(err.message, 'error') }
  }
  const sourceLabel = state => ({ ready: 'Авторизован', reauthorize: 'Требует авторизации' })[state] || 'Не подключён'
  return <><SectionHead eyebrow="ЛИЧНЫЙ КАБИНЕТ" title="Мои персонажи" subtitle="Одна учётная запись, все ваши персонажи EVE." right={<button className="button button-primary" disabled={busy} onClick={() => startAuth('link')}><Plus size={16}/> Привязать персонажа</button>}/><ScopeDisclosure session={session}/>{session.pilot_data_enabled && <button className="text-link" disabled={busy} onClick={() => startAuth('link', [], true)}>Привязать только для идентификации</button>}<div className="inline-notice"><Shield size={17}/><span>Каждый персонаж подтверждается отдельно через EVE SSO. Закрытые данные доступны только после согласия и в пределах назначенных прав. Корпоративный источник отдельно подключает администратор сайта.</span></div><div className="character-grid">{session.characters.map((c, i) => <section className="character-card" key={c.id}><div className="character-card-top"><Avatar name={c.name} variant={i}/>{c.is_primary && <Badge tone="gold" dot={false}>ОСНОВНОЙ</Badge>}</div><h3>{c.name}</h3><p>{c.corporation_name || (c.corporation_id ? `Корпорация #${c.corporation_id}` : 'Корпорация не определена')}</p><div className="character-details"><div><span>CHARACTER ID</span><strong className="mono">{c.id}</strong></div><div><span>ИСТОЧНИК ESI</span><strong>{sourceLabel(c.source_state)}</strong></div></div>{c.scopes?.length > 0 && <p className="scope-summary">Разрешений источника ESI: {c.scopes.length} · обновлено {relative(c.source_updated_at)}</p>}<div className="character-actions"><button className="text-link" onClick={() => openPilot(c.id)}><UserRound size={14}/> Страница пилота</button>{!c.is_primary && <button className="text-link" onClick={() => primary(c.id)}><Star size={14}/> Сделать основным</button>}{session.user.is_admin && <button className="text-link" disabled={busy} onClick={openSource}><Database size={14}/> Источник</button>}<button className="text-link danger-link" onClick={() => unlink(c)}><Trash2 size={14}/> Отвязать</button></div></section>)}</div><div className="subtle-footnote"><ShieldCheck size={15}/> Каждый дополнительный персонаж подтверждается владельцем отдельно.</div></>
}

function PilotDirectory({ openPilot, screenRevision, isAdmin }) {
  const [offset, setOffset] = useState(0)
  const [query, setQuery] = useState('')
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) setRevision(value => value + 1) }, 30000)
    return () => clearInterval(timer)
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setResult(null); setError('')
    const timer = setTimeout(() => api(`/api/pilots?offset=${offset}&limit=50&q=${encodeURIComponent(query.trim())}`, { signal: controller.signal, onRefusal: () => setResult(null) })
      .then(value => {
        if (!value || !Array.isArray(value.items) || !Number.isInteger(value.total)) throw new Error('Сервер вернул некорректный список.')
        value.items.forEach(item => { pilotHash(item.id); if (typeof item.name !== 'string') throw new Error('Некорректный пилот.') })
        if (!controller.signal.aborted) { setResult(value); setError('') }
      })
      .catch(err => { if (!controller.signal.aborted) { setResult(null); setError(err.message) } })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) }), query ? 300 : 0)
    return () => { clearTimeout(timer); controller.abort() }
  }, [offset, query, screenRevision, revision])
  return <><SectionHead eyebrow="ЛИЧНЫЕ ДАННЫЕ" title="Пилоты" subtitle={isAdmin ? 'Персонажи пользователей сайта и доступные страницы по согласию.' : 'Ваши персонажи и пилоты, доступные по назначенной роли и согласию владельца.'}/>
    <div className="inline-notice"><ShieldCheck size={17}/><span>{isAdmin ? 'Superadmin видит личные категории пилотов, подтвердивших новые условия в CCP. Для старого согласия может потребоваться обычный повторный вход. Имя на сайте само по себе не подтверждает состав и не даёт данных без согласия.' : 'Доступ к составу и личным категориям — отдельные разрешения. Групповая личная роль охватывает согласившихся пилотов сайта, в том числе кандидатов извне; роль одной корпорации ограничена проверенной принадлежностью.'}</span></div>
    <section className="panel page-panel"><PanelHead icon={UserRound} title="Доступные страницы" subtitle="Доступ к каждому разделу проверяется отдельно"/>
      <div className="filters"><label className="search-field"><Search size={16}/><span className="sr-only">Поиск в списке пилотов</span><input placeholder="Поиск по имени или ID" maxLength={100} value={query} onChange={e => { setQuery(e.target.value); setOffset(0) }}/></label></div>
      {loading && !result ? <div className="loading-panel"><LoaderCircle className="spin" size={20}/> Загружаем список…</div> : error ? <Empty title="Список недоступен" description={error} action={<button className="button button-secondary" onClick={() => setRevision(v => v + 1)}>Повторить</button>}/> : result?.items.length ? <>
        {result.items.map((item, index) => <a className="pilot-directory-row" key={item.id} href={pilotHash(item.id)} onClick={event => { if (event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) { event.preventDefault(); openPilot(item.id) } }}><Avatar name={item.name} small variant={index}/><span><strong>{item.name}</strong><small>{item.corporation_name || 'Корпорация не определена'} · #{item.id}</small></span><Badge tone={item.owned ? 'gold' : item.visibility === 'site_admin' ? 'muted' : 'green'}>{item.owned ? 'Владелец' : item.visibility === 'site_admin' ? 'На сайте' : item.visibility === 'admin' ? 'Superadmin' : 'По роли'}</Badge><ChevronRight size={16}/></a>)}
        <div className="pilot-pagination"><button className="button button-secondary" disabled={offset === 0 || loading} onClick={() => setOffset(value => Math.max(0, value - 50))}>Назад</button><span>{offset + 1}–{Math.min(offset + 50, result.total)} из {result.total}</span><button className="button button-secondary" disabled={offset + 50 >= result.total || loading} onClick={() => setOffset(value => value + 50)}>Дальше</button></div>
      </> : <Empty title={query ? 'Пилоты не найдены' : 'Доступных пилотов нет'} description={query ? 'Попробуйте другое имя или Character ID.' : 'Привяжите своего персонажа или обратитесь к администратору за ролью.'}/>}
    </section></>
}

function Sources({ corp, overview, openSource }) {
  const sources = overview?.sources || []
  return <><SectionHead eyebrow="ПОДКЛЮЧЕНИЯ" title="Источники ESI" subtitle="Персонажи, предоставившие корпоративные разрешения." right={<button className="button button-primary" onClick={openSource}><Plus size={16}/> Подключить источник</button>}/><div className="inline-notice"><ShieldCheck size={17}/><span>Права сайта, разрешения ESI и игровые роли — разные вещи. Для каждого раздела нужен персонаж с подходящим scope и реальными правами в EVE. Можно подключить несколько источников и резервных персонажей.</span></div><section className="panel page-panel"><PanelHead icon={Database} title={corp ? `Источники · ${corp.name}` : 'Источники корпорации'} subtitle="Состояние авторизации не гарантирует доступ к каждому endpoint"/>{sources.length ? sources.map(s => <div className="source-row" key={s.id}><Avatar name={s.name} small/><div className="source-copy"><strong>{s.name}</strong><small>#{s.id} · {s.scopes.length} разрешений · обновлён {relative(s.updated_at)}</small><div className="scopes">{s.scopes.map(scope => <span key={scope}>{scope}</span>)}</div></div><Badge tone={s.state === 'ready' ? 'green' : 'gold'}>{s.state === 'ready' ? 'Авторизован' : 'Требует внимания'}</Badge></div>) : <Empty icon={Database} title="Источники не подключены" description="Сначала привяжите персонажа к своей учётной записи, затем подтвердите нужные разрешения через SSO." action={<button className="button button-secondary" onClick={openSource}><Plus size={15}/> Подключить источник</button>}/>}</section><section className="panel page-panel"><PanelHead icon={Activity} title="Состояние разделов" subtitle="Последняя успешная синхронизация и источник"/>{overview?.states?.length ? overview.states.map(s => <div className="sync-row" key={s.module}><strong>{MODULE_NAMES[s.module] || s.module}</strong><DataState state={s} sourceName={getSourceName(overview, s)}/></div>) : <Empty title="Синхронизация не запускалась" description="После подключения источника здесь появится состояние разделов."/>}</section></>
}
function SourceModal({ startAuth, onClose, session }) {
  const choices = [
    { key: 'members', label: 'Состав корпорации', desc: 'Список участников' },
    { key: 'contracts', label: 'Корпоративные контракты', desc: 'Список контрактов корпорации' },
    { key: 'citadels', label: 'Цитадели Upwell', desc: 'Структуры, таймеры и срок топлива' },
    { key: 'pos', label: 'POS', desc: 'Базы и их топливо' },
    { key: 'finance', label: 'Финансы', desc: 'Балансы, журнал и рыночные сделки' },
  ]
  const [selected, setSelected] = useState(['members'])
  const toggle = key => setSelected(prev => prev.includes(key) ? prev.filter(x => x !== key) : [...prev, key])
  const proceed = () => {
    const modules = session.pilot_data_enabled || session.corporate_extended_enabled ? ['members', 'contracts', 'citadels', 'pos', 'wallets', 'journal', 'transactions']
      : selected.flatMap(s => s === 'finance' ? ['wallets','journal','transactions'] : [s])
    startAuth('source', modules)
  }
  return <Modal title={'Подключить источник ESI'} onClose={onClose}><p className="modal-intro">В EVE SSO выберите только своего персонажа, который уже привязан к вашей учётной записи и состоит в нужной корпорации. Его владелец сам подтверждает разрешения; пароль CCP сайту не передаётся.</p>{session.pilot_data_enabled ? <ScopeDisclosure session={session}/> : session.corporate_extended_enabled ? <CorporateDisclosure session={session}/> : <div className="choice-list">{choices.map(c => <label className="choice" key={c.key}><input type="checkbox" checked={selected.includes(c.key)} onChange={() => toggle(c.key)}/><span className="choice-text"><strong>{c.label}</strong><small>{c.desc}</small></span></label>)}</div>}<div className="modal-warning"><AlertCircle size={16}/> Источник начнёт использоваться сразу. Повторная авторизация заменяет прежний набор разрешений персонажа; при отключённых личных данных это может потребовать их повторного согласия.</div><div className="modal-actions"><button className="button button-secondary" onClick={onClose}>Отмена</button><button className="button button-primary" onClick={proceed} disabled={!session.pilot_data_enabled && !session.corporate_extended_enabled && !selected.length}>Продолжить в EVE SSO <ArrowRight size={15}/></button></div></Modal>
}

function Admin({ session, corps, notify, openPilot }) {
  const [users, setUsers] = useState([])
  const [roles, setRoles] = useState([])
  const [audit, setAudit] = useState([])
  const [tab, setTab] = useState('assignments')
  const [selectedUser, setSelectedUser] = useState('')
  const [selectedRole, setSelectedRole] = useState('')
  const [scope, setScope] = useState('group')
  const [editId, setEditId] = useState(null)
  const [roleName, setRoleName] = useState('')
  const [rolePermissions, setRolePermissions] = useState([])
  const [loading, setLoading] = useState(true)
  const load = useCallback(async () => {
    try {
      const [u, r, a] = await Promise.all([api('/api/admin/users'), api('/api/admin/roles'), api('/api/admin/audit')])
      setUsers(u); setRoles(r); setAudit(a); setSelectedUser(v => v || u[0]?.id || ''); setSelectedRole(v => v || r[0]?.id || '')
    } catch (err) { notify(err.message, 'error') } finally { setLoading(false) }
  }, [notify])
  useEffect(() => { load() }, [load])
  async function assign(e) {
    e.preventDefault()
    try { await api('/api/admin/assignments', { method: 'POST', body: { user_id: selectedUser, role_id: selectedRole, corporation_id: scope === 'group' ? null : Number(scope) }, csrf: session.csrf }); await load(); notify('Роль назначена') } catch (err) { notify(err.message, 'error') }
  }
  async function revoke(id) {
    if (!window.confirm('Отозвать это назначение роли?')) return
    try { await api(`/api/admin/assignments/${id}`, { method: 'DELETE', csrf: session.csrf }); await load(); notify('Назначение отозвано') } catch (err) { notify(err.message, 'error') }
  }
  async function save(e) {
    e.preventDefault()
    const previous = roles.find(role => role.id === editId)
    const addedPersonal = rolePermissions.filter(key => PILOT_PERMISSIONS.includes(key) && !previous?.permissions.includes(key))
    if (editId && addedPersonal.length && !window.confirm(
      'Изменение роли затронет все её назначения. Новые личные категории станут доступны в пределах области назначения и при подходящем согласии пилота. Область «Вся группа + кандидаты» охватывает всех подключённых пилотов с новым согласием, включая кандидатов. Продолжить?'
    )) return
    try { await api(editId ? `/api/admin/roles/${editId}` : '/api/admin/roles', { method: editId ? 'PUT' : 'POST', body: { name: roleName, permissions: rolePermissions }, csrf: session.csrf }); setEditId(null); setRoleName(''); setRolePermissions([]); await load(); notify('Роль сохранена') } catch (err) { notify(err.message, 'error') }
  }
  function editRole(role) {
    setEditId(role.id); setRoleName(role.name); setRolePermissions(role.permissions); setTab('roles')
  }
  async function removeRole(role) {
    if (!window.confirm(`Удалить роль «${role.name}»? Все её назначения будут отозваны.`)) return
    try { await api(`/api/admin/roles/${role.id}`, { method: 'DELETE', csrf: session.csrf }); if (editId === role.id) { setEditId(null); setRoleName(''); setRolePermissions([]) }; await load(); notify('Роль удалена') } catch (err) { notify(err.message, 'error') }
  }
  const selectedRoleInfo = roles.find(role => role.id === selectedRole)
  const selectedPersonal = personalPermissions(selectedRoleInfo)
  if (loading) return <div className="loading-panel"><LoaderCircle className="spin" size={20}/> Загружаем настройки…</div>
  return <><SectionHead eyebrow="АДМИНИСТРИРОВАНИЕ" title="Доступ и роли" subtitle="Разрешения сайта с областью действия на корпорацию или всю группу."/><div className="inline-notice"><Shield size={17}/><span>Роли сайта не выдают игровых ролей. Superadmin после дополнительного кода видит все категории пилотов, подтвердивших новые условия. У остальных пользователей личные категории нужно указать в роли.</span></div><section className="panel page-panel"><div className="tabs"><button className={tab === 'assignments' ? 'active' : ''} onClick={() => setTab('assignments')}>Назначения</button><button className={tab === 'roles' ? 'active' : ''} onClick={() => setTab('roles')}>Роли и разрешения</button><button className={tab === 'audit' ? 'active' : ''} onClick={() => setTab('audit')}>Аудит</button></div>
    {tab === 'assignments' && <><PanelHead icon={Users} title="Назначить роль" subtitle="Для личных категорий вся группа также включает согласившихся пилотов сайта и кандидатов из других корпораций"/><form className="admin-form" onSubmit={assign}><label>Пользователь<select className="input" value={selectedUser} onChange={e => setSelectedUser(e.target.value)} required><option value="" disabled>Выберите пользователя</option>{users.map(u => <option key={u.id} value={u.id}>{u.characters.map(c => c.name).join(', ') || u.id}</option>)}</select></label><label>Роль<select className="input" value={selectedRole} onChange={e => setSelectedRole(e.target.value)} required><option value="" disabled>Выберите роль</option>{roles.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</select></label><label>Область<select className="input" value={scope} onChange={e => setScope(e.target.value)}><option value="group">Вся группа + кандидаты (личные категории)</option>{corps.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label><button className="button button-primary" disabled={!selectedUser || !selectedRole}><Plus size={15}/> Назначить</button></form>{selectedRoleInfo && <div className={`role-access-summary ${selectedPersonal.length ? '' : 'role-access-empty'}`}><ShieldCheck size={17}/><div><strong>Роль «{selectedRoleInfo.name}» · {selectedPersonal.length ? `личные категории: ${selectedPersonal.length} из ${PILOT_PERMISSIONS.length}` : 'нет прав на личные категории'}</strong><p>{selectedPersonal.length ? selectedPersonal.map(key => PERMISSION_NAMES[key]).join(' · ') : 'Эта роль не открывает личные данные других пилотов. Доступ к своим данным и другие назначения проверяются отдельно.'}</p><p>Фактический доступ зависит также от области назначения, согласия пилота, разрешений CCP и включения личных данных на сервере.</p><button type="button" className="text-link" onClick={() => editRole(selectedRoleInfo)}>Изменить разрешения этой роли</button></div></div>}<div className="list-heading">ПОЛЬЗОВАТЕЛИ И НАЗНАЧЕНИЯ</div>{users.map(u => <div className="admin-user" key={u.id}><div className="admin-user-header"><Avatar small name={u.characters[0]?.name || u.id}/><div><strong>{u.characters.length ? u.characters.map((c, i) => <React.Fragment key={c.id}>{i > 0 && ', '}<a className="admin-char-link" href={pilotHash(c.id)} onClick={event => { if (event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) { event.preventDefault(); openPilot(c.id) } }}>{c.name}</a></React.Fragment>) : 'Пользователь без персонажа'}</strong><small>{u.characters.length} персонажей · нажмите имя, чтобы открыть страницу</small></div></div><div className="assignment-list">{u.assignments?.map(a => {
      const role = roles.find(r => r.id === a.role_id)
      const personal = personalPermissions(role)
      return <div className="assignment" key={a.id}><span><b>{a.role_name}</b><small>{a.corporation_id ? corps.find(c => c.id === a.corporation_id)?.name || `Корпорация #${a.corporation_id}` : 'Вся группа + кандидаты (личные категории)'}</small>{role && <small className={personal.length ? 'assignment-permissions' : 'assignment-permissions assignment-permissions-empty'}>{personal.length ? `Личные категории: ${personal.map(key => PERMISSION_NAMES[key].replace('Пилот · ', '')).join(', ')}` : 'Личные категории: нет'}</small>}{role && <button type="button" className="text-link assignment-edit" onClick={() => editRole(role)}>Проверить разрешения роли</button>}</span><button className="icon-button" title="Отозвать роль" aria-label={`Отозвать роль ${a.role_name}`} onClick={() => revoke(a.id)}><X size={15}/></button></div>
    })}{u.grants?.length > 0 && <div className="legacy-note">Прямые разрешения: {u.grants.map(g => `${PERMISSION_NAMES[g.permission] || g.permission} (#${g.corporation_id})`).join(', ')}</div>}{!u.assignments?.length && !u.grants?.length && <div className="legacy-note">Нет назначенных ролей</div>}</div></div>)}</>}
    {tab === 'roles' && <><PanelHead icon={ShieldCheck} title="Роли платформы" subtitle="Изменение роли влияет на все её назначения"/><div className="role-layout"><div className="role-list">{roles.map(r => <div className="role-row" key={r.id}><div><strong>{r.name}</strong><small>{r.permissions.map(p => PERMISSION_NAMES[p]).join(' · ') || 'Без разрешений'}</small></div><button className="text-link" onClick={() => editRole(r)}>Изменить</button><button className="icon-button" title="Удалить роль" aria-label={`Удалить роль ${r.name}`} onClick={() => removeRole(r)}><Trash2 size={15}/></button></div>)}</div><form className="role-form" onSubmit={save}><h3>{editId ? 'Изменить роль' : 'Новая роль'}</h3><label>Название<input className="input" maxLength={80} value={roleName} onChange={e => setRoleName(e.target.value)} placeholder="Например, Наблюдатель" required/></label><span className="form-label">РАЗРЕШЕНИЯ НА ПРОСМОТР</span><p className="role-privacy-hint">Director по умолчанию не получает личные данные. Отметьте нужные категории явно. Назначение на всю группу охватывает и кандидатов вне корпораций по новым условиям согласия; назначение на одну корпорацию — только её подтверждённых участников.</p><button type="button" className="text-link" onClick={() => setRolePermissions(current => [...new Set([...current, ...PILOT_PERMISSIONS])])}>Отметить все личные категории</button><button type="button" className="text-link" onClick={() => setRolePermissions(current => [...new Set([...current, ...EXTENDED_PERMISSIONS])])}>Отметить дополнительные корпоративные категории</button>{Object.entries(PERMISSION_NAMES).map(([key, label]) => <label className="check-line" key={key}><input type="checkbox" checked={rolePermissions.includes(key)} onChange={() => setRolePermissions(p => p.includes(key) ? p.filter(x => x !== key) : [...p, key])}/>{label}</label>)}<div className="form-actions"><button className="button button-primary">{editId ? 'Сохранить' : 'Создать роль'}</button>{editId && <button type="button" className="button button-secondary" onClick={() => { setEditId(null); setRoleName(''); setRolePermissions([]) }}>Отмена</button>}</div></form></div></>}
    {tab === 'audit' && <><PanelHead icon={Shield} title="Журнал аудита" subtitle="Последние действия платформы без токенов и секретов"/>{audit.length ? audit.map((a,i) => <div className="audit-row" key={`${a.created_at}-${i}`}><span><strong>{a.action}</strong><small>{a.details || 'Действие пользователя'}</small></span><time>{date(a.created_at)}</time></div>) : <Empty title="Записей пока нет"/>}</>}
  </section></>
}

function Integrations({ session, notify }) {
  const [status, setStatus] = useState(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { api('/api/admin/integrations').then(setStatus).catch(e => notify(e.message, 'error')) }, [notify])
  async function test() {
    setBusy(true)
    try { const result = await api('/api/admin/discord/test', { method: 'POST', csrf: session.csrf }); notify(result.message || (result.state === 'sent' ? 'Тестовое сообщение отправлено' : 'Состояние: ' + result.state), result.state === 'sent' ? 'success' : 'info') } catch (err) { notify(err.message, 'error') } finally { setBusy(false) }
  }
  return <><SectionHead eyebrow="ПОДКЛЮЧЕНИЯ" title="Интеграции" subtitle="Каналы доставки событий корпоративной группы."/><div className="integration-grid"><section className="integration-card"><div className="integration-top"><span className="discord-icon"><Bell size={21}/></span><Badge tone={status?.discord_configured ? 'green' : 'muted'}>{status?.discord_configured ? 'Настроен' : 'Не настроен'}</Badge></div><h3>Discord</h3><p>Основной канал: бот публикует обнаруженные события в выбранном канале сервера.</p><div className="integration-details"><span>КАНАЛ</span><strong>{status?.discord_channel_id || 'Не указан'}</strong></div><button className="button button-secondary" onClick={test} disabled={busy}><Bell size={15}/> Тестовое сообщение</button><small className="integration-hint">Настройка токена бота и ID канала выполняется на сервере. Секреты не вводятся на этой странице.</small></section><section className="integration-card muted-card"><div className="integration-top"><span className="integration-icon"><Radio size={21}/></span><Badge tone="muted">Не подключён</Badge></div><h3>Telegram</h3><p>Резервный канал уведомлений. Срок его включения ещё не согласован.</p><div className="integration-details"><span>СТАТУС</span><strong>Не реализован</strong></div></section></div><div className="inline-notice"><AlertCircle size={17}/><span>При сетевом сбое доставка может остаться неподтверждённой; автоматический повтор таких сообщений отключён, чтобы не создавать дубликаты. Статус доступен в ленте событий.</span></div></>
}

function CorpWorkspace({ corp, session, view, navigate, openPilot, notify, openSource, refreshSession, startAuth, allCorps, screenRevision, onCorporateDenied, busy }) {
  const [workspace, setWorkspace] = useState(initialWorkspace)
  const [refreshing, setRefreshing] = useState(false)
  const refreshingRef = useRef(false)
  refreshingRef.current = refreshing
  const [revision, setRevision] = useState(0)
  const [syncing, setSyncing] = useState(false)
  const [nameRefreshTick, setNameRefreshTick] = useState(0)
  const nameRefreshAttempts = useRef(0)
  const permittedModules = Object.keys(MODULE_NAMES).filter(m => corp.permissions.includes(MODULE_PERMISSIONS[m]))
  // Restrict synchronously on a changed corporation permission, before the next
  // network round-trip or effect has completed.
  const { overview, datasets, events, denied, blocked, error } = restrictWorkspace(workspace, corp.permissions)
  const effectiveCorp = { ...corp, permissions: corp.permissions.filter(p => !denied.includes(p)) }
  useEffect(() => {
    let alive = true
    const controller = new AbortController()
    const granted = corp.permissions
    setWorkspace(previous => restrictWorkspace(previous, granted))
    const load = async () => {
      setRefreshing(true)
      const read = async (suffix, permission, valid) => {
        let refusalReported = false
        let timedOut = false
        const requestController = new AbortController()
        const cancel = () => requestController.abort()
        controller.signal.addEventListener('abort', cancel, { once: true })
        // A stuck local endpoint must not keep the entire screen in a loading
        // state forever. This is a temporary read failure, not an ESI retry.
        const timeout = setTimeout(() => { timedOut = true; cancel() }, 30000)
        const hideRefusedData = () => {
          if (alive && !requestController.signal.aborted) {
            refusalReported = true
            setWorkspace(previous => revokeWorkspace(previous, granted, permission ? [permission] : [], !permission))
          }
        }
        try {
          const value = await api(`/api/corporations/${corp.id}/${suffix}`, { signal: requestController.signal, onRefusal: hideRefusedData })
          if (!valid(value)) throw new ApiError('Сервер вернул некорректные данные.', 502)
          if (suffix === 'overview') {
            const removed = granted.filter(p => !value.permissions.includes(p))
            if (removed.length && alive && !requestController.signal.aborted) {
              setWorkspace(previous => revokeWorkspace(previous, granted, removed, removed.length === granted.length))
            }
          }
          return value
        } catch (error) {
          const err = timedOut && !controller.signal.aborted
            ? new ApiError('Сервер слишком долго отвечает.', 408) : error
          if (alive && !controller.signal.aborted && !isTemporaryReadError(err)) {
            // A 401/403 or another definitive refusal must not leave stale
            // confidential data visible while other requests are still pending.
            if (!refusalReported) hideRefusedData()
            if (!permission && err.status !== 401) onCorporateDenied(corp.id, err.message)
          }
          throw err
        } finally {
          clearTimeout(timeout)
          controller.signal.removeEventListener('abort', cancel)
        }
      }
      // Commit each local response as it arrives instead of waiting for the
      // slowest endpoint. Keep the full round to confirm denied groups only
      // after all of their reads and the overview have succeeded together.
      const pending = () => ({ status: 'pending' })
      const results = { overview: pending(), events: pending(),
        records: Object.fromEntries(permittedModules.map(module => [module, pending()])) }
      const settle = (key, module, result) => {
        if (!alive || controller.signal.aborted) return
        if (module) results.records[module] = result
        else results[key] = result
        // React may apply the updater later, after another response arrives.
        const current = { ...results, records: { ...results.records } }
        setWorkspace(previous => reconcileWorkspace(previous, granted, current))
      }
      const track = (key, module, promise) => promise.then(
        value => settle(key, module, { status: 'fulfilled', value }),
        reason => settle(key, module, { status: 'rejected', reason }),
      )
      // These read only the app's stored snapshots; none starts an ESI sync.
      const requests = [
        track('overview', null, read('overview', null, value => Boolean(value && value.counts && Array.isArray(value.states) && Array.isArray(value.permissions)))),
        track('events', null, read('events', null, Array.isArray)),
        ...permittedModules.map(m => track('records', m, read(`records/${m}`, MODULE_PERMISSIONS[m], value => Boolean(value && Array.isArray(value.items))))),
      ]
      await Promise.all(requests)
      if (alive && !controller.signal.aborted) setRefreshing(false)
    }
    load()
    return () => { alive = false; controller.abort() }
  // CorpWorkspace is remounted on account/corporation changes; revisions refresh the screen.
  }, [corp.id, corp.permissions.join(','), revision, screenRevision, onCorporateDenied])
  const pendingNameModule = permittedModules.find(module => datasets[module]?.names_pending)
  const pendingNameSnapshot = pendingNameModule ? datasets[pendingNameModule] : null
  useEffect(() => { nameRefreshAttempts.current = 0 }, [pendingNameModule])
  useEffect(() => {
    // Re-read only the affected authorized local module once names arrive;
    // never trigger a corporate ESI synchronization from this screen refresh.
    if (!pendingNameModule || !pendingNameSnapshot || refreshing) return undefined
    const controller = new AbortController()
    const permission = MODULE_PERMISSIONS[pendingNameModule]
    const delay = Math.min(120000, 5000 * (2 ** Math.min(nameRefreshAttempts.current, 5)))
    const timer = setTimeout(async () => {
      if (document.hidden) return
      nameRefreshAttempts.current += 1
      const refuse = () => {
        if (!controller.signal.aborted)
          setWorkspace(previous => revokeWorkspace(previous, corp.permissions, [permission]))
      }
      try {
        const value = await api(`/api/corporations/${corp.id}/records/${pendingNameModule}`, {
          signal: controller.signal, onRefusal: refuse,
        })
        if (!value || !Array.isArray(value.items)) throw new ApiError('Сервер вернул некорректные данные.', 502)
        if (!controller.signal.aborted) setWorkspace(previous => {
          // Do not restore a refused permission or overwrite a newer read.
          if (previous.blocked || previous.denied.includes(permission) || previous.datasets[pendingNameModule] !== pendingNameSnapshot) return previous
          return { ...previous, datasets: { ...previous.datasets, [pendingNameModule]: value } }
        })
      } catch (err) {
        if (!controller.signal.aborted && !isTemporaryReadError(err)) refuse()
      } finally { if (!controller.signal.aborted) setNameRefreshTick(v => v + 1) }
    }, delay)
    return () => { clearTimeout(timer); controller.abort() }
  }, [corp.id, corp.permissions.join(','), pendingNameModule, pendingNameSnapshot, refreshing, nameRefreshTick])

  useEffect(() => {
    if (!syncing) return undefined
    const interval = setInterval(() => { if (!document.hidden && !refreshingRef.current) setRevision(r => r + 1) }, 15000)
    const timeout = setTimeout(() => setSyncing(false), 120000)
    return () => { clearInterval(interval); clearTimeout(timeout) }
  }, [syncing])
  const runSync = async () => {
    if (!session.user.is_admin) { setRevision(r => r + 1); return }
    try {
      const result = await api(`/api/corporations/${corp.id}/sync`, { method: 'POST', csrf: session.csrf })
      notify(result.message); setSyncing(true); setTimeout(() => { if (!document.hidden) setRevision(r => r + 1) }, 1500)
    } catch (err) { notify(err.message, 'error') }
  }
  const activePage = ALL_PAGES.find(p => p.id === view) || PAGES[0]
  const notLoaded = title => refreshing || !error
    ? <div className="loading-panel"><LoaderCircle className="spin" size={22}/> Загружаем данные…</div>
    : <Empty title={title} description="Не удалось получить данные с сервера сайта. Попробуйте ещё раз."/>
  let page
  if (blocked && !['characters', 'admin', 'integrations'].includes(view)) page = <Empty title="Нет доступа к корпорации" description="Данные скрыты до подтверждения доступа."/>
  else if ((activePage.permission && !effectiveCorp.permissions.includes(activePage.permission)) || (activePage.anyPermission && !activePage.anyPermission.some(p => effectiveCorp.permissions.includes(p)))) page = <Empty title="Раздел недоступен" description="Администратор может выдать разрешение для этой корпорации."/>
  else if (activePage.admin && !session.user.is_admin) page = <Empty title="Раздел недоступен" description="Требуются права администратора."/>
  else if (view === 'members') page = datasets.members ? <Members data={datasets.members} overview={overview} openPilot={openPilot} corpId={corp.id} isAdmin={session.user.is_admin} screenRevision={screenRevision}/> : notLoaded('Состав недоступен')
  else if (view === 'contracts') page = datasets.contracts ? <Contracts data={datasets.contracts} overview={overview} corpId={effectiveCorp.id} csrf={session.csrf}/> : notLoaded('Контракты недоступны')
  else if (view === 'structures') page = datasets.citadels || datasets.pos ? <Structures datasets={datasets} overview={overview}/> : notLoaded('Структуры недоступны')
  else if (view === 'finance') page = datasets.wallets || datasets.journal || datasets.transactions ? <Finance datasets={datasets} overview={overview} refreshing={refreshing}/> : notLoaded('Финансы недоступны')
  else if (view === 'corporate-extra') page = <CorporateExtraPage key={corp.id} corp={effectiveCorp} api={api} screenRevision={screenRevision}/>
  else if (view === 'events') page = events !== null ? <Events events={events}/> : notLoaded('Лента событий недоступна')
  else if (view === 'characters') page = <Characters session={session} refreshSession={refreshSession} notify={notify} startAuth={startAuth} openSource={openSource} openPilot={openPilot} busy={busy}/>
  else if (view === 'sources') page = overview ? <Sources corp={corp} overview={overview} openSource={openSource}/> : notLoaded('Источники недоступны')
  else if (view === 'admin') page = <Admin session={session} corps={allCorps} notify={notify} openPilot={openPilot}/>
  else if (view === 'integrations') page = <Integrations session={session} notify={notify}/>
  else page = overview ? <Overview corp={effectiveCorp} overview={overview} datasets={datasets} events={events} navigate={navigate} openPilot={openPilot} csrf={session.csrf} refreshing={refreshing}/> : notLoaded('Обзор недоступен')
  return <><div className="content-heading"><div><div className="breadcrumbs"><span>КОРПОРАТИВНЫЙ ЦЕНТР</span><ChevronRight size={13}/><b>{activePage.label.toUpperCase()}</b></div><h1>{view === 'overview' ? 'Обзор корпорации' : activePage.label}</h1><p>{view === 'overview' ? <>С возвращением, <strong>{session.user.name}</strong> <span className="hello-star">✦</span></> : corp.name + (corp.ticker ? ` · [${corp.ticker}]` : '')}</p></div><div className="content-heading-actions"><span className="heading-date"><Clock3 size={14}/> {date(Date.now() / 1000, false)}</span><button className="button button-secondary sync-button" onClick={runSync} disabled={refreshing}><RefreshCw size={15} className={refreshing ? 'spin' : ''}/> {session.user.is_admin ? 'Обновить данные' : 'Обновить экран'}</button></div></div>{error && <div className="inline-notice error-notice" role="alert"><AlertCircle size={17}/><span>{error}</span><button onClick={() => setRevision(r => r + 1)}>Повторить</button></div>}{page}<div className="subtle-footnote"><RefreshCw size={13}/><span>Экран обновляется каждые 5 минут в активной вкладке; получение из ESI зависит от кеша и доступа.</span></div><footer className="footer"><span>© КОРПУС · CORPORATION PLATFORM</span><span><ShieldCheck size={13}/> ДАННЫЕ EVE — ТОЛЬКО ДЛЯ ЧТЕНИЯ</span></footer></>
}

function App() {
  const [session, setSession] = useState(null)
  const [corps, setCorps] = useState([])
  const [corpId, setCorpId] = useState(null)
  const [view, setView] = useState(() => pilotIdFromHash(window.location.hash) ? 'pilot' : ALL_PAGES.some(p => p.id === window.location.hash.slice(1)) ? window.location.hash.slice(1) : 'overview')
  const [pilotId, setPilotId] = useState(() => pilotIdFromHash(window.location.hash))
  const [toast, setToast] = useState(null)
  const [busy, setBusy] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [sourceOpen, setSourceOpen] = useState(false)
  const [bootError, setBootError] = useState('')
  const [corpsError, setCorpsError] = useState(null)
  const [screenRevision, setScreenRevision] = useState(0)
  const corpsRequest = useRef(null)
  const sessionVersion = useRef(0)
  const sessionIdentity = useRef(null)
  const notify = useCallback((message, kind = 'success') => { setToast({ message, kind, id: Date.now() }) }, [])
  useEffect(() => { if (!toast) return undefined; const timer = setTimeout(() => setToast(null), 5200); return () => clearTimeout(timer) }, [toast])
  const applySession = useCallback(data => {
    const identity = data.authenticated && data.user && !data.user.needs_mfa
      ? `${data.mode}:${data.user.id}:${Boolean(data.user.is_admin)}` : null
    if (!identity || identity !== sessionIdentity.current) {
      // Never carry a prior account's corporation list into a new account/MFA state.
      corpsRequest.current?.abort()
      setCorps([])
      setCorpId(null)
      setCorpsError(null)
      setMenuOpen(false)
      setSourceOpen(false)
    }
    sessionIdentity.current = identity
    setSession(data)
  }, [])
  const refreshSession = useCallback(async () => {
    const version = ++sessionVersion.current
    const data = await readLiveSession()
    if (version === sessionVersion.current) applySession(data)
    return data
  }, [applySession])
  useEffect(() => {
    const clearCorporateAccess = () => {
      sessionVersion.current++
      sessionIdentity.current = null
      corpsRequest.current?.abort()
      setCorps([])
      setCorpId(null)
      setCorpsError(null)
      setMenuOpen(false)
      setSourceOpen(false)
    }
    const handleSessionExpired = () => {
      clearCorporateAccess()
      // Hide the previous account immediately even if /api/session is offline.
      setSession(current => current ? { ...current, authenticated: false, user: null, characters: [], csrf: null } : current)
      notify('Сессия истекла. Войдите снова.', 'error')
    }
    const handleMfaRequired = () => {
      clearCorporateAccess()
      setSession(current => current?.authenticated && current.user
        ? { ...current, user: { ...current.user, needs_mfa: true } } : current)
    }
    const handleBackendMismatch = () => {
      clearCorporateAccess()
      setSession(null)
      setBootError(SERVER_MISMATCH)
    }
    window.addEventListener('korpus:mfa-required', handleMfaRequired)
    window.addEventListener('korpus:session-expired', handleSessionExpired)
    window.addEventListener('korpus:backend-mismatch', handleBackendMismatch)
    return () => {
      window.removeEventListener('korpus:mfa-required', handleMfaRequired)
      window.removeEventListener('korpus:session-expired', handleSessionExpired)
      window.removeEventListener('korpus:backend-mismatch', handleBackendMismatch)
    }
  }, [notify])
  useEffect(() => {
    let alive = true
    const version = ++sessionVersion.current
    ;(async () => {
      try {
        const s = await readLiveSession()
        if (alive && version === sessionVersion.current) applySession(s)
      } catch (err) { if (alive) setBootError(err.message) }
    })()
    const params = new URLSearchParams(window.location.search)
    const auth = params.get('auth')
    if (auth) {
      const messages = { login: 'Вход через EVE SSO выполнен', linked: 'Персонаж привязан', source: 'Источник авторизован. Данные появятся после синхронизации.', failed: 'Авторизация не завершена. Проверьте настройки, выбранного персонажа и повторите попытку.', owner_changed: 'Владелец персонажа не совпадает с прежней привязкой или не подтверждён. Обратитесь к администратору.' }
      notify(messages[auth] || 'Авторизация завершена', ['failed', 'owner_changed'].includes(auth) ? 'error' : 'success')
      params.delete('auth')
      const query = params.toString()
      history.replaceState({}, '', `${location.pathname}${query ? `?${query}` : ''}${location.hash}`)
      if (auth === 'source') setView('sources')
      if (auth === 'linked') setView('characters')
    }
    return () => { alive = false }
  }, [notify, applySession])
  const loadCorps = useCallback(async () => {
    corpsRequest.current?.abort()
    const controller = new AbortController()
    corpsRequest.current = controller
    try {
      const data = await api('/api/corporations', { signal: controller.signal, onRefusal: status => {
        if (!controller.signal.aborted) {
          setCorps([])
          setCorpId(null)
          setCorpsError({ message: `Ошибка запроса (${status})`, temporary: false, corporate: false })
        }
      } })
      if (controller.signal.aborted) return
      if (!Array.isArray(data) || data.some(c => !c || typeof c.id !== 'number' || typeof c.name !== 'string' || !Array.isArray(c.permissions))) {
        throw new ApiError('Сервер вернул некорректный список корпораций.', 502)
      }
      setCorps(data)
      setCorpId(current => data.some(c => c.id === current) ? current : data[0]?.id || null)
      setCorpsError(null)
    } catch (err) {
      if (!controller.signal.aborted) {
        const temporary = isTemporaryReadError(err)
        if (!temporary) { setCorps([]); setCorpId(null) }
        setCorpsError({ message: err.message, temporary, corporate: false })
      }
    } finally {
      if (corpsRequest.current === controller) corpsRequest.current = null
    }
  }, [])
  const handleCorporateDenied = useCallback((id, message) => {
    // Invalidate an older in-flight permission list before removing this corp.
    corpsRequest.current?.abort()
    setCorps(current => current.filter(c => c.id !== id))
    setCorpId(current => current === id ? null : current)
    setCorpsError({ message, temporary: false, corporate: true })
  }, [])
  useEffect(() => {
    if (!session?.authenticated || session.user?.needs_mfa) return undefined
    loadCorps()
    return () => corpsRequest.current?.abort()
  }, [session?.authenticated, session?.user?.needs_mfa, session?.user?.id, session?.user?.is_admin, loadCorps])
  useEffect(() => {
    if (!session?.authenticated || session.user?.needs_mfa) return undefined
    return watchScreenRefresh(() => {
      // Reload permissions as well as displayed data; these are local GETs only.
      loadCorps()
      setScreenRevision(r => r + 1)
    })
  }, [session?.authenticated, session?.user?.needs_mfa, session?.user?.id, session?.user?.is_admin, loadCorps])
  useEffect(() => {
    const fromHash = () => {
      const id = pilotIdFromHash(location.hash)
      setPilotId(id)
      const page = location.hash.slice(1)
      setView(id ? 'pilot' : ALL_PAGES.some(p => p.id === page) ? page : 'overview')
    }
    window.addEventListener('popstate', fromHash)
    window.addEventListener('hashchange', fromHash)
    return () => { window.removeEventListener('popstate', fromHash); window.removeEventListener('hashchange', fromHash) }
  }, [])
  const navigate = page => {
    setPilotId(null); setView(page)
    history.pushState({}, '', `${location.pathname}${location.search}#${page}`)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }
  const openPilot = id => {
    setPilotId(id); setView('pilot')
    history.pushState({}, '', `${location.pathname}${location.search}${pilotHash(id)}`)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }
  const startAuth = async (purpose, modules = [], basic = false) => {
    setBusy(true)
    try {
      const data = await api('/api/auth/start', { method: 'POST', body: { purpose, modules, basic }, csrf: session?.csrf })
      const destination = new URL(data.url)
      if (destination.protocol !== 'https:' || destination.hostname !== 'login.eveonline.com') throw new Error('Неверный адрес EVE SSO')
      window.location.assign(destination.href)
    } catch (err) { notify(err.message, 'error'); setBusy(false) }
  }
  const logout = async () => {
    try { await api('/api/auth/logout', { method: 'POST', csrf: session.csrf }); setCorps([]); setCorpId(null); await refreshSession(); navigate('overview') }
    catch (err) { notify(err.message, 'error') }
  }
  const corp = corps.find(c => c.id === corpId) || corps[0] || null
  let body
  if (bootError) body = <div className="single-screen"><div className="mfa-card"><AlertTriangle size={26}/><h1>Сервер недоступен</h1><p>{bootError}</p><button className="button button-primary" onClick={() => location.reload()}>Повторить</button></div></div>
  else if (!session) body = <div className="single-screen splash"><BrandMark size={45}/><LoaderCircle className="spin" size={19}/></div>
  else if (!session.authenticated) body = <LoginScreen session={session} startLogin={basic => startAuth('login', [], basic)} busy={busy}/>
  else if (session.user.needs_mfa) body = <MfaScreen session={session} onVerified={refreshSession} logout={logout} notify={notify}/>
  else body = <div className="app-shell">
    <Sidebar session={session} corp={corp} corps={corps} setCorp={setCorpId} view={view} navigate={navigate} logout={logout} open={menuOpen} setOpen={setMenuOpen}/>
    <main className="main-area">
      <div className="topbar"><div className="topbar-left"><button className="icon-button mobile-menu" onClick={() => setMenuOpen(true)} aria-label="Открыть меню"><Menu size={20}/></button><span className="topbar-mark"><span className="status-dot"/> КОРПОРАТИВНАЯ ПЛАТФОРМА</span><span className="topbar-separator"/><span className="topbar-context">EVE ONLINE</span></div><div className="topbar-right"><span className="topbar-readonly"><ShieldCheck size={15}/> ТОЛЬКО ЧТЕНИЕ</span><button className="topbar-avatar" title="Мои персонажи" onClick={() => navigate('characters')}><Avatar name={session.user.name} small/></button></div></div>
      <div className="content-wrap">
        {corpsError && <div className="inline-notice error-notice" role="alert"><AlertCircle size={17}/><span>{corpsError.temporary
          ? `Не удалось обновить список корпораций: ${corpsError.message} ${corps.length ? 'Показаны ранее полученные данные; права могли измениться.' : ''}`
          : corpsError.corporate ? 'Доступ к корпорации не подтверждён. Её данные скрыты.' : `Не удалось получить доступ к списку корпораций: ${corpsError.message} Данные скрыты.`}</span><button onClick={() => { loadCorps(); setScreenRevision(r => r + 1) }}>Повторить</button></div>}
        {view === 'pilot' && pilotId ? <PilotPage key={`${session.mode}:${session.user.id}:${session.user.is_admin}:${pilotId}`} id={pilotId} session={session} api={api} navigate={navigate} startAuth={startAuth} authorizationDisclosure={<ScopeDisclosure session={session}/>} notify={notify} screenRevision={screenRevision} busy={busy}/> : view === 'pilots' ? <PilotDirectory key={session.user.id} openPilot={openPilot} screenRevision={screenRevision} isAdmin={session.user.is_admin}/> : corp ? <CorpWorkspace key={`${session.mode}:${session.user.id}:${session.user.is_admin}:${corp.id}`} corp={corp} session={session} view={view} navigate={navigate} openPilot={openPilot} notify={notify} openSource={() => setSourceOpen(true)} refreshSession={refreshSession} startAuth={startAuth} allCorps={corps} screenRevision={screenRevision} onCorporateDenied={handleCorporateDenied} busy={busy}/> : <>
          <div className="content-heading"><div><div className="breadcrumbs"><span>КОРПОРАТИВНЫЙ ЦЕНТР</span><ChevronRight size={13}/><b>{(ALL_PAGES.find(p => p.id === view)?.label || 'Обзор').toUpperCase()}</b></div><h1>{ALL_PAGES.find(p => p.id === view)?.label || 'Обзор'}</h1><p>Единая корпоративная группа</p></div></div>
          {view === 'characters' ? <Characters session={session} refreshSession={refreshSession} notify={notify} startAuth={startAuth} openSource={() => setSourceOpen(true)} openPilot={openPilot} busy={busy}/> : view === 'admin' && session.user.is_admin ? <Admin session={session} corps={corps} notify={notify} openPilot={openPilot}/> : view === 'integrations' && session.user.is_admin ? <Integrations session={session} notify={notify}/> : view === 'sources' && session.user.is_admin ? <Sources corp={null} overview={null} openSource={() => setSourceOpen(true)}/> : <section className="panel"><Empty title={corpsError ? 'Список корпораций недоступен' : 'Корпорация не подключена'} description={corpsError ? 'Проверьте соединение или права и повторите попытку.' : session.user.is_admin ? 'Привяжите персонажа, затем авторизуйте его как корпоративный источник ESI.' : 'Обратитесь к администратору за доступом к корпоративным разделам.'} action={!corpsError && session.user.is_admin && <button className="button button-primary" onClick={() => setSourceOpen(true)}><Plus size={15}/> Подключить источник</button>}/></section>}
        </>}
      </div>
    </main>
    {sourceOpen && session.user.is_admin && <SourceModal session={session} startAuth={startAuth} onClose={() => setSourceOpen(false)}/>}
  </div>
  return <>{body}{toast && <div className={`toast toast-${toast.kind}`} role="status">{toast.kind === 'error' ? <AlertCircle size={17}/> : <Check size={17}/>}<span>{toast.message}</span><button onClick={() => setToast(null)} aria-label="Закрыть уведомление"><X size={15}/></button></div>}</>
}

export default App
