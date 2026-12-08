import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { watchScreenRefresh } from './autoRefresh'
import { MODULE_PERMISSIONS, initialWorkspace, isTemporaryReadError, reconcileWorkspace, restrictWorkspace, revokeWorkspace } from './workspaceData'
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
const PERMISSION_NAMES = { members: 'Состав', contracts: 'Контракты', structures: 'Структуры', finance: 'Финансы' }
const PAGES = [
  { id: 'overview', label: 'Обзор', icon: LayoutDashboard },
  { id: 'members', label: 'Состав', icon: Users, permission: 'members' },
  { id: 'contracts', label: 'Контракты', icon: FileText, permission: 'contracts' },
  { id: 'structures', label: 'Структуры', icon: Boxes, permission: 'structures' },
  { id: 'finance', label: 'Финансы', icon: Wallet, permission: 'finance' },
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
  // Respond to explicit access failures as soon as headers arrive; a slow or
  // interrupted error body must not leave the previous private data visible.
  if (signal?.aborted) throw new DOMException('Запрос отменён', 'AbortError')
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
  return number(n, 2)
}
function date(value, withTime = true) {
  if (!value) return '—'
  const d = typeof value === 'number' ? new Date(value * 1000) : new Date(value)
  if (Number.isNaN(d.getTime())) return '—'
  return new Intl.DateTimeFormat('ru-RU', { day: '2-digit', month: 'short', ...(withTime ? { hour: '2-digit', minute: '2-digit' } : { year: 'numeric' }) }).format(d).replace('.', '')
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
  if (!state) return <div className={`data-state data-state-warning ${compact ? 'compact' : ''}`}><AlertCircle size={14}/><span>{label ? `${label}: ` : ''}нет синхронизации. Нужен авторизованный источник ESI.</span></div>
  const running = state.status === 'running'
  const ttl = ({ members: 3600, contracts: 900, citadels: 3600, pos: 3600, wallets: 900, journal: 3600, transactions: 3600 })[state.module] || 3600
  const stale = state.last_success && Date.now() / 1000 - state.last_success > ttl * 2
  const bad = ['error', 'no_source', 'partial'].includes(state.status) || (!running && stale)
  const retry = ['error', 'no_source', 'partial'].includes(state.status) && state.next_allowed_at > Date.now() / 1000
  return <div className={`data-state ${bad ? 'data-state-warning' : ''} ${compact ? 'compact' : ''}`}>
    {bad ? <AlertTriangle size={14}/> : running ? <RefreshCw size={14}/> : <CheckCircle2 size={14}/>}
    <span>{label ? `${label}: ` : ''}{bad ? (state.last_error || (stale ? 'данные могли устареть' : 'данные могут быть неполными')) : running ? 'обновление…' : 'обновлено'}
      {state.last_success ? ` · ${relative(state.last_success)}` : ''}
      {state.source_character_id ? ` · источник: ${sourceName || `#${state.source_character_id}`}` : ''}
      {retry ? ` · следующая попытка не раньше ${date(state.next_allowed_at)}` : ''}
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

function LoginScreen({ session, enterDemo, startLogin, busy }) {
  return <div className="login-layout"><div className="login-art"><div className="login-brand"><BrandMark/><div><strong>КОРПУС</strong><small>КОРПОРАТИВНАЯ ПЛАТФОРМА</small></div></div><div className="login-art-copy"><span className="eyebrow">EVE ONLINE · CORPORATION PLATFORM</span><h1>Всё, что важно<br/>вашей корпорации.</h1><p>Один центр для пилотов, структур, контрактов и финансов.</p></div><span className="login-art-foot">01 / КОМАНДНЫЙ ЦЕНТР</span></div>
    <div className="login-content"><div className="login-card"><span className="eyebrow">ДОБРО ПОЖАЛОВАТЬ НА БОРТ</span><h1>Вход в КОРПУС</h1><p>Корпоративные данные EVE Online в одном месте. Без игровых действий — только просмотр.</p>
      {session.mode === 'demo' ? <><div className="inline-notice"><AlertCircle size={17}/><span><b>Демонстрационный режим.</b> Показаны вымышленные персонажи и данные. Подключение к EVE отключено.</span></div><button className="button button-primary button-wide" onClick={enterDemo} disabled={busy}>{busy ? <LoaderCircle className="spin" size={17}/> : <ArrowRight size={17}/>} Открыть демонстрацию</button><p className="login-hint">Для работы с настоящими данными администратор должен настроить EVE SSO на сервере.</p></> : <><button className="button button-primary button-wide" onClick={startLogin} disabled={busy || !session.sso_configured}><ExternalLink size={17}/> Войти через EVE Online</button><p className="login-hint"><ShieldCheck size={14}/> Пароль CCP вводится только на официальной странице EVE SSO.</p></>}
      <div className="login-footer">КОРПУС <span>READ-ONLY · v0.1</span></div></div></div></div>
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
  const showPage = page => (!page.permission || permissions.includes(page.permission)) && (!page.admin || session.user.is_admin)
  return <><div className={`sidebar-scrim ${open ? 'visible' : ''}`} onClick={() => setOpen(false)}/><aside className={`sidebar ${open ? 'sidebar-open' : ''}`}>
    <div className="brand"><BrandMark size={35}/><div className="brand-text"><strong>КОРПУС<span className="brand-period">.</span></strong><small>CORPORATION PLATFORM</small></div><button className="icon-button mobile-close" aria-label="Закрыть меню" onClick={() => setOpen(false)}><X size={18}/></button></div>
    <div className="corp-picker"><span className="sidebar-label">КОРПОРАЦИЯ</span><div className="corp-picker-inner"><span className="corp-emblem"><BrandMark size={22}/></span><div className="corp-picker-label"><strong>{corp?.name || 'Нет корпораций'}</strong><small>{corp?.ticker ? `[${corp.ticker}]` : 'Выберите источник'}</small></div><ChevronDown size={15}/><select aria-label="Выбрать корпорацию" value={corp?.id || ''} onChange={e => setCorp(Number(e.target.value))} disabled={!corps.length}>{!corps.length && <option value="">Нет корпораций</option>}{corps.map(c => <option key={c.id} value={c.id}>{c.name} [{c.ticker}]</option>)}</select></div></div>
    <div className="nav-scroll"><div className="sidebar-label nav-label">НАВИГАЦИЯ</div><nav aria-label="Основная навигация">{PAGES.filter(showPage).map(({ id, label, icon: Icon }) => <button key={id} className={`nav-item ${view === id ? 'nav-active' : ''}`} onClick={() => { navigate(id); setOpen(false) }}><Icon size={17} strokeWidth={1.65}/><span>{label}</span>{view === id && <span className="nav-active-mark"/>}</button>)}</nav>
      <div className="sidebar-label nav-label secondary-label">УПРАВЛЕНИЕ</div><nav aria-label="Управление">{AUX_PAGES.filter(showPage).map(({ id, label, icon: Icon }) => <button key={id} className={`nav-item ${view === id ? 'nav-active' : ''}`} onClick={() => { navigate(id); setOpen(false) }}><Icon size={17} strokeWidth={1.65}/><span>{label}</span>{view === id && <span className="nav-active-mark"/>}</button>)}</nav></div>
    <div className="sidebar-bottom"><div className="sidebar-mode"><span className="status-dot"/><span>{session.mode === 'demo' ? 'ДЕМО-ДАННЫЕ' : 'ТОЛЬКО ЧТЕНИЕ ESI'}</span><span className="mode-code">V 0.1</span></div><div className="user-line"><button className="profile-button" onClick={() => { navigate('characters'); setOpen(false) }}><Avatar name={session.user.name} small/><span className="profile-copy"><strong>{session.user.name}</strong><small>{session.user.is_admin ? 'Superadmin' : 'Пилот'}</small></span></button><button className="icon-button logout-button" onClick={logout} title="Выйти" aria-label="Выйти"><LogOut size={16}/></button></div></div>
  </aside></>
}

function MetricCard({ icon: Icon, color, label, value, unit, detail, onClick, index }) {
  return <button className="metric-card" onClick={onClick}><div className="metric-top"><IconBox icon={Icon} color={color}/><span className="metric-index">0{index}</span></div><span className="metric-label">{label}</span><div className="metric-value">{value}<small>{unit}</small></div><div className="metric-foot"><span>{detail}</span><ArrowUpRight size={15}/></div></button>
}
function getSourceName(overview, state) { return overview?.sources?.find(s => s.id === state?.source_character_id)?.name }
function MemberRow({ item, index = 0 }) {
  const [open, setOpen] = useState(false)
  const name = item.name || `Персонаж #${item.id}`
  return <><button type="button" className="member-row" onClick={() => setOpen(true)} aria-label={`Карточка пилота ${name}`}><span className="member-name"><Avatar name={item.name || `#${item.id}`} small variant={index}/><span><strong>{name}</strong><small>Пилот корпорации</small></span></span><span className="member-id mono" data-label="CHARACTER ID">{item.id}</span><span data-label="ПОДКЛЮЧЕНИЕ"><Badge tone={item.linked_to_site ? 'green' : 'muted'}>{item.linked_to_site ? 'Подключён' : 'Не подключён'}</Badge></span><ChevronRight className="row-chevron" size={15}/></button>{open && <Modal title={name} onClose={() => setOpen(false)}><p className="modal-intro">Персонаж найден в корпоративном списке ESI. Подключение к сайту не открывает его личные данные без отдельного разрешения.</p><dl className="detail-list"><div><dt>Character ID</dt><dd className="mono">{item.id}</dd></div><div><dt>На платформе</dt><dd>{item.linked_to_site ? 'Подключён' : 'Не подключён'}</dd></div><div><dt>Получено</dt><dd>{date(item._observed_at)}</dd></div></dl></Modal>}</>
}
function ContractRow({ item }) {
  const [open, setOpen] = useState(false)
  const value = item.price ?? item.reward
  const title = item.title || `Контракт #${item.contract_id}`
  const fields = [
    ['ID контракта', `#${item.contract_id}`], ['Тип', TYPE_LABELS[item.type] || item.type],
    ['Статус', statusLabel(item.status)], ['Издатель', item.issuer_name || (item.issuer_id ? `#${item.issuer_id}` : null)],
    ['Назначен', item.assignee_id ? `#${item.assignee_id}` : null], ['Принят', item.acceptor_id ? `#${item.acceptor_id}` : null],
    ['Создан', item.date_issued ? date(item.date_issued) : null], ['Истекает', item.date_expired ? date(item.date_expired) : null],
    ['Срок выполнения', item.days_to_complete != null ? `${item.days_to_complete} дн.` : null],
    ['Цена', item.price != null ? `${isk(item.price)} ISK` : null], ['Награда', item.reward != null ? `${isk(item.reward)} ISK` : null],
    ['Залог', item.collateral != null ? `${isk(item.collateral)} ISK` : null],
    ['Начальная локация', item.start_location_id ? `#${item.start_location_id}` : null],
    ['Конечная локация', item.end_location_id ? `#${item.end_location_id}` : null],
  ].filter(([, v]) => v != null && v !== '')
  return <><button type="button" className="contract-row" onClick={() => setOpen(true)} aria-label={`Карточка ${title}`}><span className="contract-main"><span className="contract-icon"><FileText size={15}/></span><span><strong>{title}</strong><small>#{item.contract_id} · {TYPE_LABELS[item.type] || item.type || 'Тип не указан'}</small></span></span><span className="contract-value" data-label="СУММА">{value !== undefined ? `${isk(value, true)} ISK` : '—'}<small>{item.price !== undefined ? 'цена' : item.reward !== undefined ? 'награда' : ''}</small></span><span data-label="СТАТУС"><Badge tone={contractTone(item.status)}>{statusLabel(item.status)}</Badge>{item._archived && <small className="archive-label">архив</small>}</span><span className="contract-date" data-label="СРОК">{date(item.date_expired, false)}</span></button>{open && <Modal title={title} onClose={() => setOpen(false)}><p className="modal-intro">Корпоративный контракт · {item._archived ? 'архивная запись, текущий статус в ESI не подтверждён' : 'последняя полученная запись ESI'}</p><dl className="detail-list">{fields.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl><div className="modal-warning"><CircleHelp size={16}/> Содержимое и ставки контракта в этой тестовой версии ещё не загружаются.</div></Modal>}</>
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

function Overview({ corp, overview, datasets, events, navigate, session }) {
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
  const metrics = [
    has('members') && { icon: Users, color: 'blue', label: 'Состав корпорации', value: known('members') ? number(overview.counts.members) : '—', detail: known('members') ? `${number(overview.linked_members)} подключено к сайту` : 'Нет данных ESI', to: 'members' },
    has('contracts') && { icon: FileText, color: 'gold', label: 'Контракты', value: known('contracts') ? number(overview.counts.contracts) : '—', detail: known('contracts') ? `${number(active)} открыто или в работе` : 'Нет данных ESI', to: 'contracts' },
    has('structures') && { icon: Boxes, color: 'purple', label: 'Структуры', value: known('citadels') && known('pos') ? number((overview.counts.citadels || 0) + (overview.counts.pos || 0)) : '—', detail: known('citadels') && known('pos') ? `${number(overview.counts.citadels)} Upwell · ${number(overview.counts.pos)} POS` : 'Данные могут быть неполными', to: 'structures' },
    has('finance') && { icon: Wallet, color: 'green', label: 'Кошельки корпорации', value: overview.wallet_total !== null ? isk(overview.wallet_total, true) : '—', unit: overview.wallet_total !== null ? 'ISK' : '', detail: known('wallets') ? 'Баланс подразделений' : 'Нет данных ESI', to: 'finance' },
  ].filter(Boolean)
  return <>
    <div className="hero"><div className="hero-copy"><div className="hero-kicker"><span className="tiny-cross">✦</span> КОМАНДНЫЙ ЦЕНТР <span className="hero-divider"/> {session.mode === 'demo' ? 'ДЕМО' : 'EVE ONLINE'}</div><h1>Всё важное.<br/><em>В одном месте.</em></h1><p>Состав, контракты, структуры и финансы вашей корпорации — под контролем.</p>{has('members') && <button className="hero-link" onClick={() => navigate('members')}>Перейти к составу <ArrowRight size={14}/></button>}</div><div className="hero-coordinates"><span>КОРПОРАЦИЯ / {corp.ticker || 'EVE'}</span><b>01 <i>/ 04</i></b></div><span className="hero-bottom-label">КОРПОРАТИВНАЯ ГРУППА <span>●</span> {corp.name.toUpperCase()}</span></div>
    <div className="block-heading"><div><span className="eyebrow">ВАША КОРПОРАЦИЯ</span><h2>Сводка</h2></div><div className="heading-note"><span className="status-dot"/> {session.mode === 'demo' ? 'Демонстрационные данные' : 'По данным ESI'}</div></div>
    <div className="metrics-grid">{metrics.map((m, i) => <MetricCard key={m.to} {...m} index={i + 1} onClick={() => navigate(m.to)}/>)}</div>
    <div className="dashboard-grid"><div className="dashboard-left">
      {has('members') && <section className="panel"><PanelHead icon={Users} title="Состав корпорации" subtitle="Участники по данным ESI" action="Весь состав" onAction={() => navigate('members')}/><DataState state={states.members} sourceName={getSourceName(overview, states.members)} compact/>{sortedMembers.length ? <><div className="table-labels members-labels"><span>ПИЛОТ</span><span>CHARACTER ID</span><span>НА САЙТЕ</span><span/></div>{sortedMembers.slice(0, 5).map((m, i) => <MemberRow item={m} index={i} key={m.id}/>)}</> : <Empty title={known('members') ? 'В списке нет участников' : 'Состав ещё не загружен'} description="Подключённые к сайту персонажи и полный состав — разные списки."/>}</section>}
      {has('contracts') && <section className="panel"><PanelHead icon={FileText} title="Корпоративные контракты" subtitle="Последние доступные записи" action="Все контракты" onAction={() => navigate('contracts')}/><DataState state={states.contracts} sourceName={getSourceName(overview, states.contracts)} compact/>{sortedContracts.length ? <div>{sortedContracts.slice(0, 4).map(c => <ContractRow item={c} key={c.contract_id}/>)}</div> : <Empty title={known('contracts') ? 'Контрактов не найдено' : 'Контракты ещё не загружены'} description="Личные контракты в этом разделе не отображаются."/>}</section>}
    </div><div className="dashboard-right">
      {has('structures') && <section className="panel"><PanelHead icon={Boxes} title="Структуры" subtitle="Цитадели и POS" action="Подробнее" onAction={() => navigate('structures')}/><DataState label="Upwell" state={states.citadels} sourceName={getSourceName(overview, states.citadels)} compact/><DataState label="POS" state={states.pos} sourceName={getSourceName(overview, states.pos)} compact/><div className="structure-overview">{[...citadels.map(item => ({ item, isPos: false })), ...pos.map(item => ({ item, isPos: true }))].slice(0, 3).map(({ item, isPos }) => <StructureItem item={item} isPos={isPos} key={item.structure_id || item.starbase_id}/>)}{!citadels.length && !pos.length && <Empty title="Нет данных о структурах" description="Проверьте источник и права в EVE."/>}</div><div className="panel-bottom-line"><span>UPWELL / POS</span><span>{known('citadels') && known('pos') ? `${citadels.length} / ${pos.length}` : '—'}</span></div></section>}
      <section className="panel"><PanelHead icon={Activity} title="Лента событий" subtitle="Изменения в корпорации" action="Все" onAction={() => navigate('events')}/>{events === null ? <Empty title="Лента событий недоступна" description="Не удалось загрузить события с сервера сайта."/> : events.length ? events.slice(0, 4).map(e => <EventRow key={e.id} event={e}/>) : <Empty title="Новых событий нет" description="События появятся после обнаружения изменений."/>}<div className="event-note"><span className="status-dot"/> {session.mode === 'demo' ? 'Показаны примеры событий' : 'Уведомления зависят от интервалов ESI'}</div></section>
    </div></div>
  </>
}

function Members({ data, overview }) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [visible, setVisible] = useState(30)
  const all = data?.items || []
  const items = useMemo(() => [...all].filter(m => `${m.name || ''} ${m.id}`.toLowerCase().includes(query.toLowerCase().trim()) && (filter === 'all' || (filter === 'linked' ? m.linked_to_site : !m.linked_to_site))).sort((a, b) => (a.name || String(a.id)).localeCompare(b.name || String(b.id))), [all, query, filter])
  const linked = all.filter(m => m.linked_to_site).length
  return <><SectionHead eyebrow="КОРПОРАТИВНЫЕ ДАННЫЕ / 01" title="Состав корпорации" subtitle="Полный список участников из ESI и их связь с платформой."/><div className="page-stat-strip"><div><span>ВСЕГО В СОСТАВЕ</span><strong>{data?.state?.last_success ? number(all.length) : '—'}</strong></div><div><span>ПОДКЛЮЧЕНО К САЙТУ</span><strong>{data?.state?.last_success ? number(linked) : '—'}</strong></div><div><span>БЕЗ ПОДКЛЮЧЕНИЯ</span><strong>{data?.state?.last_success ? number(all.length - linked) : '—'}</strong></div></div><section className="panel page-panel"><PanelHead icon={Users} title="Пилоты корпорации" subtitle="Связь с сайтом не означает доступ к личным данным"/><DataState state={data?.state} sourceName={getSourceName(overview, data?.state)}/><div className="filters"><label className="search-field"><Search size={16}/><span className="sr-only">Поиск пилота</span><input placeholder="Поиск по имени или ID" value={query} onChange={e => { setQuery(e.target.value); setVisible(30) }}/></label><label className="select-field"><SlidersHorizontal size={15}/><span className="sr-only">Статус подключения</span><select value={filter} onChange={e => { setFilter(e.target.value); setVisible(30) }}><option value="all">Все пилоты</option><option value="linked">Подключённые</option><option value="unlinked">Не подключённые</option></select><ChevronDown size={14}/></label><span className="filter-count">Найдено: {items.length}</span></div>{items.length ? <><div className="table-labels members-labels"><span>ПИЛОТ</span><span>CHARACTER ID</span><span>НА САЙТЕ</span><span/></div>{items.slice(0, visible).map((m, i) => <MemberRow item={m} key={m.id} index={i}/>)}{visible < items.length && <button className="show-more" onClick={() => setVisible(v => v + 30)}>Показать ещё <ChevronDown size={15}/></button>}</> : <Empty icon={Users} title={all.length ? 'Ничего не найдено' : data?.state?.last_success ? 'В составе нет участников' : 'Состав ещё не загружен'} description={all.length ? 'Попробуйте изменить запрос или фильтр.' : 'Нужен персонаж-источник с доступом к составу корпорации.'}/>}</section></>
}

function Contracts({ data, overview, mode }) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [type, setType] = useState('all')
  const [visible, setVisible] = useState(30)
  const all = data?.items || []
  const snapshotCount = data?.state?.last_snapshot_count
  const archivedCount = all.filter(c => c._archived).length
  const items = useMemo(() => [...all].filter(c => `${c.contract_id} ${c.title || ''} ${c.issuer_name || ''} ${c.issuer_id || ''} ${c.assignee_id || ''} ${c.acceptor_id || ''}`.toLowerCase().includes(query.toLowerCase().trim()) && (type === 'all' || c.type === type) && (filter === 'all' || (filter === 'active' ? ACTIVE_CONTRACTS.has(c.status) && !c._archived : filter === 'archive' ? c._archived : c.status === filter))).sort((a, b) => (b.date_issued || '').localeCompare(a.date_issued || '')), [all, query, filter, type])
  return <><SectionHead eyebrow="КОРПОРАТИВНЫЕ ДАННЫЕ / 02" title="Контракты" subtitle="Контракты корпорации; личные контракты здесь не смешиваются."/><div className="inline-notice"><CircleHelp size={17}/><span>ESI обычно возвращает контракты за последние 30 дней и находящиеся в работе. Более старые записи сохраняются только после их загрузки.</span></div><section className="panel page-panel"><PanelHead icon={FileText} title="Корпоративные контракты" subtitle="Просмотр без изменения в игре"/><DataState state={data?.state} sourceName={getSourceName(overview, data?.state)}/>{data?.state?.last_success && <p className="snapshot-note">{Number.isInteger(snapshotCount) ? <>{mode === 'demo' ? 'Демонстрационная выборка' : 'Последняя принятая выборка ESI'}: <strong>{number(snapshotCount)}</strong></> : 'Количество в последней выборке пока неизвестно; появится после следующей успешной синхронизации.'} <span>· Сохранено на сайте: <strong>{number(all.length)}</strong>, из них в архиве: <strong>{number(archivedCount)}</strong></span></p>}<div className="filters"><label className="search-field"><Search size={16}/><span className="sr-only">Поиск контракта</span><input placeholder="Название, ID или издатель" value={query} onChange={e => { setQuery(e.target.value); setVisible(30) }}/></label><label className="select-field"><SlidersHorizontal size={15}/><span className="sr-only">Фильтр контрактов</span><select value={filter} onChange={e => { setFilter(e.target.value); setVisible(30) }}><option value="all">Все контракты</option><option value="active">Активные</option><option value="outstanding">Открытые</option><option value="in_progress">В работе</option><option value="archive">Архив</option></select><ChevronDown size={14}/></label><label className="select-field"><span className="sr-only">Тип контракта</span><select value={type} onChange={e => { setType(e.target.value); setVisible(30) }}><option value="all">Все типы</option><option value="courier">Доставка</option><option value="item_exchange">Обмен</option><option value="auction">Аукцион</option><option value="loan">Заём</option></select><ChevronDown size={14}/></label><span className="filter-count">Найдено: {items.length}</span></div>{items.length ? <><div className="table-labels contracts-labels"><span>КОНТРАКТ</span><span>СУММА</span><span>СТАТУС</span><span>ИСТЕКАЕТ</span></div>{items.slice(0, visible).map(c => <ContractRow key={c.contract_id} item={c}/>)}{visible < items.length && <button className="show-more" onClick={() => setVisible(v => v + 30)}>Показать ещё <ChevronDown size={15}/></button>}</> : <Empty icon={FileText} title={all.length ? 'Ничего не найдено' : 'Нет сохранённых контрактов'} description={all.length ? 'Попробуйте изменить фильтры.' : data?.state?.last_success ? 'Проверьте, что контракт относится к корпорации и доступен через ESI. Старые записи сохраняются, только если были загружены раньше.' : 'Подключите источник ESI или дождитесь синхронизации.'}/>}</section></>
}

function Structures({ datasets, overview }) {
  const [filter, setFilter] = useState('all')
  const cit = datasets.citadels?.items || []
  const pos = datasets.pos?.items || []
  const states = [datasets.citadels?.state, datasets.pos?.state]
  return <><SectionHead eyebrow="КОРПОРАТИВНЫЕ ДАННЫЕ / 03" title="Структуры" subtitle="Корпоративные Upwell-структуры и POS в одном разделе."/><div className="inline-notice"><CircleHelp size={17}/><span>Для Upwell отображается срок работы топлива, если он доступен через ESI. Это не количество блоков. Skyhooks и Sovereignty Hubs в этой версии не включены.</span></div><section className="panel page-panel"><PanelHead icon={Boxes} title="Инфраструктура" subtitle="Только просмотр · управление в игре недоступно"/><div className="two-states"><DataState label="Upwell" state={states[0]} sourceName={getSourceName(overview, states[0])}/><DataState label="POS" state={states[1]} sourceName={getSourceName(overview, states[1])}/></div><div className="tabs"><button className={filter === 'all' ? 'active' : ''} onClick={() => setFilter('all')}>Все <span>{cit.length + pos.length}</span></button><button className={filter === 'citadels' ? 'active' : ''} onClick={() => setFilter('citadels')}>Upwell <span>{cit.length}</span></button><button className={filter === 'pos' ? 'active' : ''} onClick={() => setFilter('pos')}>POS <span>{pos.length}</span></button></div>{(filter === 'all' || filter === 'citadels') && (cit.length ? <div className="structure-list"><div className="list-heading">ЦИТАДЕЛИ И UPWELL</div>{cit.map(item => <StructureItem item={item} key={item.structure_id}/>)}</div> : <Empty icon={Boxes} title="Нет данных Upwell" description="Проверьте авторизацию источника или дождитесь синхронизации."/>)}{(filter === 'all' || filter === 'pos') && (pos.length ? <div className="structure-list"><div className="list-heading">ЗВЁЗДНЫЕ БАЗЫ · POS</div>{pos.map(item => <StructureItem item={item} isPos key={item.starbase_id}/>)}</div> : <Empty icon={Radio} title="Нет данных POS" description="Отдельный источник с доступом к POS может потребоваться."/>)}</section></>
}

function Finance({ datasets, overview }) {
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
  return <><SectionHead eyebrow="КОРПОРАТИВНЫЕ ДАННЫЕ / 04" title="Финансы" subtitle="Балансы, журнал кошелька и рыночные сделки корпорации."/><div className="inline-notice"><CircleHelp size={17}/><span>Журнал и рыночные сделки — разные представления операций; их нельзя складывать. История ESI ограничена, старые данные накапливаются при работе сервиса.</span></div><section className="panel page-panel"><PanelHead icon={Wallet} title="Корпоративные финансы" subtitle="Только для чтения · ISK"/><div className="tabs">{[['wallets','Кошельки'], ['journal','Журнал'], ['transactions','Сделки']].map(([id, label]) => <button key={id} className={tab === id ? 'active' : ''} onClick={() => { setTab(id); setVisible(30) }}>{label}</button>)}</div><DataState state={data?.state} sourceName={getSourceName(overview, data?.state)}/><div className="filters"><label className="select-field"><SlidersHorizontal size={15}/><span className="sr-only">Подразделение кошелька</span><select value={division} onChange={resetVisible(setDivision)}><option value="all">Все подразделения</option>{[1,2,3,4,5,6,7].map(i => <option value={i} key={i}>Подразделение {i}</option>)}</select><ChevronDown size={14}/></label>{tab !== 'wallets' && <><label className="date-filter">С <input aria-label="С даты UTC" type="date" value={fromDate} onChange={resetVisible(setFromDate)}/></label><label className="date-filter">По <input aria-label="По дату UTC" type="date" value={toDate} onChange={resetVisible(setToDate)}/></label></>}{tab === 'journal' && <label className="select-field"><span className="sr-only">Тип операции</span><select value={direction} onChange={resetVisible(setDirection)}><option value="all">Все операции</option><option value="income">Поступления</option><option value="expense">Расходы</option></select><ChevronDown size={14}/></label>}<span className="filter-count">Записей: {items.length}</span></div>{tab === 'journal' && <div className="journal-summary"><div><span>ПОСТУПЛЕНИЯ</span><strong>{amounts.length ? `+${isk(income, true)} ISK` : '—'}</strong></div><div><span>РАСХОДЫ</span><strong>{amounts.length ? `−${isk(expense, true)} ISK` : '—'}</strong></div><p>По отфильтрованным загруженным записям журнала; история может быть неполной. Включая внутренние переводы.</p></div>}{items.length ? <>{tab === 'wallets' ? <div className="wallet-grid">{items.map(w => <div className="wallet-card" key={w.division}><IconBox icon={Wallet} color="green"/><div><span>ПОДРАЗДЕЛЕНИЕ {w.division}</span><strong>{isk(w.balance)} <small>ISK</small></strong></div></div>)}</div> : items.slice(0, visible).map(item => <div className="finance-row" key={`${item.division}-${item.id || item.transaction_id}`}><span className={`finance-icon ${(item.amount ?? (item.is_buy ? -1 : 1)) < 0 ? 'negative' : 'positive'}`}>{(item.amount ?? (item.is_buy ? -1 : 1)) < 0 ? <ArrowUpRight size={16}/> : <ArrowDownLeft size={16}/>}</span><span className="finance-copy"><strong>{tab === 'journal' ? item.description || item.ref_type?.replaceAll('_',' ') || 'Операция' : `${item.is_buy ? 'Покупка' : 'Продажа'} · ${item.type_name || `Тип #${item.type_id}`}`}</strong><small>Подразделение {item.division} · {date(item.date)}</small></span><span className="finance-amount">{tab === 'journal' ? (item.amount === undefined ? '—' : `${item.amount > 0 ? '+' : ''}${isk(item.amount)} ISK`) : `${number(item.quantity)} × ${isk(item.unit_price)} ISK`}</span></div>)}{visible < items.length && tab !== 'wallets' && <button className="show-more" onClick={() => setVisible(v => v + 30)}>Показать ещё <ChevronDown size={15}/></button>}</> : <Empty icon={Wallet} title="Нет данных для отображения" description="Проверьте разрешения источника, фильтры и состояние синхронизации."/>}</section></>
}

function Events({ events, mode }) {
  return <><SectionHead eyebrow="МОНИТОРИНГ" title="Лента событий" subtitle="Изменения, обнаруженные во время синхронизации."/><div className="inline-notice"><CircleHelp size={17}/><span>События появляются после следующего успешного опроса ESI, а не мгновенно. Начальная загрузка используется как исходное состояние.</span></div><section className="panel page-panel"><PanelHead icon={Activity} title="Последние события" subtitle={mode === 'demo' ? 'Примеры для демонстрации' : 'До 100 последних событий'}/>{events.length ? events.map(e => <div key={e.id}><EventRow event={e}/><div className="delivery-label">Discord: {({ sent: 'отправлено', pending: 'в очереди', sending: 'отправляется', failed: 'ошибка', uncertain: 'доставка не подтверждена', not_configured: 'не настроен', demo: 'демонстрация' })[e.delivery_state] || e.delivery_state}{e.delivery_error ? ` · ${e.delivery_error}` : ''}</div></div>) : <Empty icon={Activity} title="Событий пока нет" description="Здесь будут изменения состава, контрактов и состояний структур."/>}</section></>
}

function Characters({ session, refreshSession, notify, startAuth, openSource }) {
  const [busy, setBusy] = useState(false)
  async function addCharacter() {
    if (session.mode !== 'demo') return startAuth('link')
    setBusy(true)
    try { const data = await api('/api/demo/link', { method: 'POST', body: {}, csrf: session.csrf }); await refreshSession(); notify(`${data.name} добавлен в демонстрации`) }
    catch (err) { notify(err.message, 'error') } finally { setBusy(false) }
  }
  async function primary(id) {
    try { await api(`/api/me/characters/${id}/primary`, { method: 'POST', csrf: session.csrf }); await refreshSession(); notify('Основной персонаж изменён') } catch (err) { notify(err.message, 'error') }
  }
  async function unlink(c) {
    if (!window.confirm(`Отвязать ${c.name}? Используемый им токен источника будет удалён.`)) return
    try { await api(`/api/me/characters/${c.id}`, { method: 'DELETE', csrf: session.csrf }); await refreshSession(); notify(`${c.name} отвязан`) } catch (err) { notify(err.message, 'error') }
  }
  return <><SectionHead eyebrow="ЛИЧНЫЙ КАБИНЕТ" title="Мои персонажи" subtitle="Одна учётная запись, все ваши персонажи EVE." right={<button className="button button-primary" disabled={busy} onClick={addCharacter}><Plus size={16}/> Привязать персонажа</button>}/><div className="inline-notice"><Shield size={17}/><span>Каждый персонаж подтверждается отдельно через EVE SSO. Вход и привязка не предоставляют доступ к личным данным без соответствующего разрешения.{session.mode === 'demo' && ' В демо добавляется вымышленный персонаж из тестового набора.'}</span></div><div className="character-grid">{session.characters.map((c, i) => <section className="character-card" key={c.id}><div className="character-card-top"><Avatar name={c.name} variant={i}/>{c.is_primary && <Badge tone="gold" dot={false}>ОСНОВНОЙ</Badge>}</div><h3>{c.name}</h3><p>{c.corporation_name || (c.corporation_id ? `Корпорация #${c.corporation_id}` : 'Корпорация не определена')}</p><div className="character-details"><div><span>CHARACTER ID</span><strong className="mono">{c.id}</strong></div><div><span>ИСТОЧНИК ESI</span><strong>{c.source_state === 'ready' ? 'Авторизован' : c.source_state === 'reauthorize' ? 'Требует авторизации' : 'Не подключён'}</strong></div></div>{c.scopes?.length > 0 && <p className="scope-summary">Разрешений ESI: {c.scopes.length} · обновлено {relative(c.source_updated_at)}</p>}<div className="character-actions">{!c.is_primary && <button className="text-link" onClick={() => primary(c.id)}><Star size={14}/> Сделать основным</button>}{session.user.is_admin && <button className="text-link" onClick={openSource}><Database size={14}/> Источник</button>}<button className="text-link danger-link" onClick={() => unlink(c)}><Trash2 size={14}/> Отвязать</button></div></section>)}</div><div className="subtle-footnote"><ShieldCheck size={15}/> Количество персонажей в рабочем режиме не ограничено небольшим фиксированным числом.</div></>
}

function Sources({ session, corp, overview, openSource }) {
  const sources = overview?.sources || []
  return <><SectionHead eyebrow="ПОДКЛЮЧЕНИЯ" title="Источники ESI" subtitle="Персонажи, предоставившие корпоративные разрешения." right={<button className="button button-primary" onClick={openSource}><Plus size={16}/> Подключить источник</button>}/><div className="inline-notice"><ShieldCheck size={17}/><span>Права сайта, разрешения ESI и игровые роли — разные вещи. Для каждого раздела нужен персонаж с подходящим scope и реальными правами в EVE. Можно подключить несколько источников и резервных персонажей.</span></div><section className="panel page-panel"><PanelHead icon={Database} title={corp ? `Источники · ${corp.name}` : 'Источники корпорации'} subtitle="Состояние авторизации не гарантирует доступ к каждому endpoint"/>{sources.length ? sources.map(s => <div className="source-row" key={s.id}><Avatar name={s.name} small/><div className="source-copy"><strong>{s.name}</strong><small>#{s.id} · {s.scopes.length} разрешений · обновлён {relative(s.updated_at)}</small><div className="scopes">{s.scopes.map(scope => <span key={scope}>{scope}</span>)}</div></div><Badge tone={s.state === 'ready' ? 'green' : 'gold'}>{s.state === 'ready' ? 'Авторизован' : 'Требует внимания'}</Badge></div>) : <Empty icon={Database} title="Источники не подключены" description="Сначала привяжите персонажа к своей учётной записи, затем подтвердите нужные разрешения через SSO." action={<button className="button button-secondary" onClick={openSource}><Plus size={15}/> Подключить источник</button>}/>}</section><section className="panel page-panel"><PanelHead icon={Activity} title="Состояние разделов" subtitle="Последняя успешная синхронизация и источник"/>{overview?.states?.length ? overview.states.map(s => <div className="sync-row" key={s.module}><strong>{MODULE_NAMES[s.module] || s.module}</strong><DataState state={s} sourceName={getSourceName(overview, s)}/></div>) : <Empty title="Синхронизация не запускалась" description="После подключения источника здесь появится состояние разделов."/>}</section>{session.mode === 'demo' && <div className="subtle-footnote"><AlertCircle size={15}/> Демонстрационные источники не содержат токенов и не обращаются к EVE.</div>}</>
}
function SourceModal({ session, startAuth, onClose, notify }) {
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
    if (session.mode === 'demo') { notify('В демо реальная авторизация отключена. Для ESI настройте live-режим.', 'info'); onClose(); return }
    const modules = selected.flatMap(s => s === 'finance' ? ['wallets','journal','transactions'] : [s])
    startAuth('source', modules)
  }
  return <Modal title="Подключить источник ESI" onClose={onClose}><p className="modal-intro">Выберите только нужные разделы. В EVE SSO выберите персонажа, который уже привязан к вашему аккаунту и состоит в нужной корпорации.</p><div className="choice-list">{choices.map(c => <label className="choice" key={c.key}><input type="checkbox" checked={selected.includes(c.key)} onChange={() => toggle(c.key)}/><span className="choice-text"><strong>{c.label}</strong><small>{c.desc}</small></span></label>)}</div><div className="modal-warning"><AlertCircle size={16}/> Повторная авторизация заменит прежний набор разрешений выбранного персонажа.</div><div className="modal-actions"><button className="button button-secondary" onClick={onClose}>Отмена</button><button className="button button-primary" onClick={proceed} disabled={!selected.length}>{session.mode === 'demo' ? 'Об авторизации' : 'Продолжить в EVE SSO'} <ArrowRight size={15}/></button></div></Modal>
}

function Admin({ session, corps, notify }) {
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
    try { await api(editId ? `/api/admin/roles/${editId}` : '/api/admin/roles', { method: editId ? 'PUT' : 'POST', body: { name: roleName, permissions: rolePermissions }, csrf: session.csrf }); setEditId(null); setRoleName(''); setRolePermissions([]); await load(); notify('Роль сохранена') } catch (err) { notify(err.message, 'error') }
  }
  async function removeRole(role) {
    if (!window.confirm(`Удалить роль «${role.name}»? Все её назначения будут отозваны.`)) return
    try { await api(`/api/admin/roles/${role.id}`, { method: 'DELETE', csrf: session.csrf }); if (editId === role.id) { setEditId(null); setRoleName(''); setRolePermissions([]) }; await load(); notify('Роль удалена') } catch (err) { notify(err.message, 'error') }
  }
  if (loading) return <div className="loading-panel"><LoaderCircle className="spin" size={20}/> Загружаем настройки…</div>
  return <><SectionHead eyebrow="АДМИНИСТРИРОВАНИЕ" title="Доступ и роли" subtitle="Разрешения сайта с областью действия на корпорацию или всю группу."/><div className="inline-notice"><Shield size={17}/><span>Роли сайта не выдают игровых ролей. Superadmin назначается серверной конфигурацией и защищён дополнительным кодом в live-режиме.</span></div><section className="panel page-panel"><div className="tabs"><button className={tab === 'assignments' ? 'active' : ''} onClick={() => setTab('assignments')}>Назначения</button><button className={tab === 'roles' ? 'active' : ''} onClick={() => setTab('roles')}>Роли и разрешения</button><button className={tab === 'audit' ? 'active' : ''} onClick={() => setTab('audit')}>Аудит</button></div>
    {tab === 'assignments' && <><PanelHead icon={Users} title="Назначить роль" subtitle="Групповая область включает все текущие и будущие корпорации группы"/><form className="admin-form" onSubmit={assign}><label>Пользователь<select className="input" value={selectedUser} onChange={e => setSelectedUser(e.target.value)} required><option value="" disabled>Выберите пользователя</option>{users.map(u => <option key={u.id} value={u.id}>{u.characters.map(c => c.name).join(', ') || u.id}</option>)}</select></label><label>Роль<select className="input" value={selectedRole} onChange={e => setSelectedRole(e.target.value)} required><option value="" disabled>Выберите роль</option>{roles.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</select></label><label>Область<select className="input" value={scope} onChange={e => setScope(e.target.value)}><option value="group">Вся группа</option>{corps.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label><button className="button button-primary" disabled={!selectedUser || !selectedRole}><Plus size={15}/> Назначить</button></form><div className="list-heading">ПОЛЬЗОВАТЕЛИ И НАЗНАЧЕНИЯ</div>{users.map(u => <div className="admin-user" key={u.id}><div className="admin-user-header"><Avatar small name={u.characters[0]?.name || u.id}/><div><strong>{u.characters.map(c => c.name).join(', ') || 'Пользователь без персонажа'}</strong><small>{u.characters.length} персонажей</small></div></div><div className="assignment-list">{u.assignments?.map(a => <div className="assignment" key={a.id}><span><b>{a.role_name}</b><small>{a.corporation_id ? corps.find(c => c.id === a.corporation_id)?.name || `Корпорация #${a.corporation_id}` : 'Вся группа'}</small></span><button className="icon-button" title="Отозвать роль" aria-label={`Отозвать роль ${a.role_name}`} onClick={() => revoke(a.id)}><X size={15}/></button></div>)}{u.grants?.length > 0 && <div className="legacy-note">Прямые разрешения: {u.grants.map(g => `${PERMISSION_NAMES[g.permission] || g.permission} (#${g.corporation_id})`).join(', ')}</div>}{!u.assignments?.length && !u.grants?.length && <div className="legacy-note">Нет назначенных ролей</div>}</div></div>)}</>}
    {tab === 'roles' && <><PanelHead icon={ShieldCheck} title="Роли платформы" subtitle="Изменение роли влияет на все её назначения"/><div className="role-layout"><div className="role-list">{roles.map(r => <div className="role-row" key={r.id}><div><strong>{r.name}</strong><small>{r.permissions.map(p => PERMISSION_NAMES[p]).join(' · ') || 'Без разрешений'}</small></div><button className="text-link" onClick={() => { setEditId(r.id); setRoleName(r.name); setRolePermissions(r.permissions) }}>Изменить</button><button className="icon-button" title="Удалить роль" aria-label={`Удалить роль ${r.name}`} onClick={() => removeRole(r)}><Trash2 size={15}/></button></div>)}</div><form className="role-form" onSubmit={save}><h3>{editId ? 'Изменить роль' : 'Новая роль'}</h3><label>Название<input className="input" maxLength={80} value={roleName} onChange={e => setRoleName(e.target.value)} placeholder="Например, Наблюдатель" required/></label><span className="form-label">РАЗРЕШЕНИЯ НА ПРОСМОТР</span>{Object.entries(PERMISSION_NAMES).map(([key, label]) => <label className="check-line" key={key}><input type="checkbox" checked={rolePermissions.includes(key)} onChange={() => setRolePermissions(p => p.includes(key) ? p.filter(x => x !== key) : [...p, key])}/>{label}</label>)}<div className="form-actions"><button className="button button-primary">{editId ? 'Сохранить' : 'Создать роль'}</button>{editId && <button type="button" className="button button-secondary" onClick={() => { setEditId(null); setRoleName(''); setRolePermissions([]) }}>Отмена</button>}</div></form></div></>}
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

function CorpWorkspace({ corp, session, view, navigate, notify, openSource, refreshSession, startAuth, allCorps, screenRevision, onCorporateDenied }) {
  const [workspace, setWorkspace] = useState(initialWorkspace)
  const [refreshing, setRefreshing] = useState(false)
  const [revision, setRevision] = useState(0)
  const [syncing, setSyncing] = useState(false)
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
        const hideRefusedData = () => {
          if (alive && !controller.signal.aborted) {
            refusalReported = true
            setWorkspace(previous => revokeWorkspace(previous, granted, permission ? [permission] : [], !permission))
          }
        }
        try {
          const value = await api(`/api/corporations/${corp.id}/${suffix}`, { signal: controller.signal, onRefusal: hideRefusedData })
          if (!valid(value)) throw new ApiError('Сервер вернул некорректные данные.', 502)
          if (suffix === 'overview') {
            const removed = granted.filter(p => !value.permissions.includes(p))
            if (removed.length && alive) {
              setWorkspace(previous => revokeWorkspace(previous, granted, removed, removed.length === granted.length))
            }
          }
          return value
        } catch (err) {
          if (alive && !controller.signal.aborted && !isTemporaryReadError(err)) {
            // A 401/403 or another definitive refusal must not leave stale
            // confidential data visible while other requests are still pending.
            if (!refusalReported) hideRefusedData()
            if (!permission && err.status !== 401) onCorporateDenied(corp.id, err.message)
          }
          throw err
        }
      }
      // These read only the app's stored snapshots; none starts an ESI sync.
      const requests = [
        read('overview', null, value => Boolean(value && value.counts && Array.isArray(value.states) && Array.isArray(value.permissions))),
        read('events', null, Array.isArray),
        ...permittedModules.map(m => read(`records/${m}`, MODULE_PERMISSIONS[m], value => Boolean(value && Array.isArray(value.items)))),
      ]
      const results = await Promise.allSettled(requests)
      if (!alive) return
      setWorkspace(previous => reconcileWorkspace(previous, granted, {
        overview: results[0], events: results[1],
        records: Object.fromEntries(permittedModules.map((module, i) => [module, results[i + 2]])),
      }))
      setRefreshing(false)
    }
    load()
    return () => { alive = false; controller.abort() }
  // CorpWorkspace is remounted on account/corporation changes; revisions refresh the screen.
  }, [corp.id, corp.permissions.join(','), revision, screenRevision, onCorporateDenied])
  useEffect(() => {
    if (!syncing) return undefined
    const interval = setInterval(() => { if (!document.hidden) setRevision(r => r + 1) }, 15000)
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
  else if (activePage.permission && !effectiveCorp.permissions.includes(activePage.permission)) page = <Empty title="Раздел недоступен" description="Администратор может выдать разрешение для этой корпорации."/>
  else if (activePage.admin && !session.user.is_admin) page = <Empty title="Раздел недоступен" description="Требуются права администратора."/>
  else if (view === 'members') page = datasets.members ? <Members data={datasets.members} overview={overview}/> : notLoaded('Состав недоступен')
  else if (view === 'contracts') page = datasets.contracts ? <Contracts data={datasets.contracts} overview={overview} mode={session.mode}/> : notLoaded('Контракты недоступны')
  else if (view === 'structures') page = datasets.citadels || datasets.pos ? <Structures datasets={datasets} overview={overview}/> : notLoaded('Структуры недоступны')
  else if (view === 'finance') page = datasets.wallets || datasets.journal || datasets.transactions ? <Finance datasets={datasets} overview={overview}/> : notLoaded('Финансы недоступны')
  else if (view === 'events') page = events !== null ? <Events events={events} mode={session.mode}/> : notLoaded('Лента событий недоступна')
  else if (view === 'characters') page = <Characters session={session} refreshSession={refreshSession} notify={notify} startAuth={startAuth} openSource={openSource}/>
  else if (view === 'sources') page = overview ? <Sources session={session} corp={corp} overview={overview} openSource={openSource}/> : notLoaded('Источники недоступны')
  else if (view === 'admin') page = <Admin session={session} corps={allCorps} notify={notify}/>
  else if (view === 'integrations') page = <Integrations session={session} notify={notify}/>
  else page = overview ? <Overview corp={effectiveCorp} overview={overview} datasets={datasets} events={events} navigate={navigate} session={session}/> : notLoaded('Обзор недоступен')
  return <><div className="content-heading"><div><div className="breadcrumbs"><span>КОРПОРАТИВНЫЙ ЦЕНТР</span><ChevronRight size={13}/><b>{activePage.label.toUpperCase()}</b></div><h1>{view === 'overview' ? 'Обзор корпорации' : activePage.label}</h1><p>{view === 'overview' ? <>С возвращением, <strong>{session.user.name}</strong> <span className="hello-star">✦</span></> : corp.name + (corp.ticker ? ` · [${corp.ticker}]` : '')}</p></div><div className="content-heading-actions"><span className="heading-date"><Clock3 size={14}/> {date(Date.now() / 1000, false)}</span><button className="button button-secondary sync-button" onClick={runSync} disabled={refreshing}><RefreshCw size={15} className={refreshing ? 'spin' : ''}/> {session.user.is_admin ? 'Обновить данные' : 'Обновить экран'}</button></div></div>{error && <div className="inline-notice error-notice" role="alert"><AlertCircle size={17}/><span>{error}</span><button onClick={() => setRevision(r => r + 1)}>Повторить</button></div>}{page}<div className="subtle-footnote"><RefreshCw size={13}/><span>Экран обновляется каждые 5 минут в активной вкладке; получение из ESI зависит от кеша и доступа.</span></div><footer className="footer"><span>© КОРПУС · CORPORATION PLATFORM</span><span><ShieldCheck size={13}/> ДАННЫЕ EVE — ТОЛЬКО ДЛЯ ЧТЕНИЯ</span></footer></>
}

function App() {
  const [session, setSession] = useState(null)
  const [corps, setCorps] = useState([])
  const [corpId, setCorpId] = useState(null)
  const [view, setView] = useState(() => ALL_PAGES.some(p => p.id === window.location.hash.slice(1)) ? window.location.hash.slice(1) : 'overview')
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
    const data = await api('/api/session')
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
    window.addEventListener('korpus:mfa-required', handleMfaRequired)
    window.addEventListener('korpus:session-expired', handleSessionExpired)
    return () => {
      window.removeEventListener('korpus:mfa-required', handleMfaRequired)
      window.removeEventListener('korpus:session-expired', handleSessionExpired)
    }
  }, [notify])
  useEffect(() => {
    let alive = true
    const version = ++sessionVersion.current
    ;(async () => {
      try {
        let s = await api('/api/session')
        if (s.mode === 'demo' && !s.authenticated && !sessionStorage.getItem('korpus-demo-logged-out')) {
          await api('/api/demo/login', { method: 'POST' })
          s = await api('/api/session')
        }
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
  const navigate = page => { setView(page); history.replaceState({}, '', `${location.pathname}${location.search}#${page}`); window.scrollTo({ top: 0, behavior: 'smooth' }) }
  const startAuth = async (purpose, modules = []) => {
    setBusy(true)
    try {
      const data = await api('/api/auth/start', { method: 'POST', body: { purpose, modules }, csrf: session?.csrf })
      const destination = new URL(data.url)
      if (destination.protocol !== 'https:' || destination.hostname !== 'login.eveonline.com') throw new Error('Неверный адрес EVE SSO')
      window.location.assign(destination.href)
    } catch (err) { notify(err.message, 'error'); setBusy(false) }
  }
  const enterDemo = async () => {
    setBusy(true)
    try { sessionStorage.removeItem('korpus-demo-logged-out'); await api('/api/demo/login', { method: 'POST' }); await refreshSession(); navigate('overview') }
    catch (err) { notify(err.message, 'error') } finally { setBusy(false) }
  }
  const logout = async () => {
    try { await api('/api/auth/logout', { method: 'POST', csrf: session.csrf }); if (session.mode === 'demo') sessionStorage.setItem('korpus-demo-logged-out', '1'); setCorps([]); setCorpId(null); await refreshSession(); navigate('overview') }
    catch (err) { notify(err.message, 'error') }
  }
  const corp = corps.find(c => c.id === corpId) || corps[0] || null
  let body
  if (bootError) body = <div className="single-screen"><div className="mfa-card"><AlertTriangle size={26}/><h1>Сервер недоступен</h1><p>{bootError}</p><button className="button button-primary" onClick={() => location.reload()}>Повторить</button></div></div>
  else if (!session) body = <div className="single-screen splash"><BrandMark size={45}/><LoaderCircle className="spin" size={19}/></div>
  else if (!session.authenticated) body = <LoginScreen session={session} enterDemo={enterDemo} startLogin={() => startAuth('login')} busy={busy}/>
  else if (session.user.needs_mfa) body = <MfaScreen session={session} onVerified={refreshSession} logout={logout} notify={notify}/>
  else body = <div className="app-shell">
    <Sidebar session={session} corp={corp} corps={corps} setCorp={setCorpId} view={view} navigate={navigate} logout={logout} open={menuOpen} setOpen={setMenuOpen}/>
    <main className="main-area">
      <div className="topbar"><div className="topbar-left"><button className="icon-button mobile-menu" onClick={() => setMenuOpen(true)} aria-label="Открыть меню"><Menu size={20}/></button><span className="topbar-mark"><span className="status-dot"/> КОРПОРАТИВНАЯ ПЛАТФОРМА</span><span className="topbar-separator"/><span className="topbar-context">EVE ONLINE</span></div><div className="topbar-right">{session.mode === 'demo' && <span className="demo-badge"><span/> ДЕМО-РЕЖИМ</span>}<span className="topbar-readonly"><ShieldCheck size={15}/> ТОЛЬКО ЧТЕНИЕ</span><button className="topbar-avatar" title="Мои персонажи" onClick={() => navigate('characters')}><Avatar name={session.user.name} small/></button></div></div>
      {session.mode === 'demo' && <div className="demo-banner"><AlertCircle size={15}/><span><strong>Демонстрация.</strong> Все персонажи и корпоративные данные вымышлены; EVE SSO и Discord не подключены.</span></div>}
      <div className="content-wrap">
        {corpsError && <div className="inline-notice error-notice" role="alert"><AlertCircle size={17}/><span>{corpsError.temporary
          ? `Не удалось обновить список корпораций: ${corpsError.message} ${corps.length ? 'Показаны ранее полученные данные; права могли измениться.' : ''}`
          : corpsError.corporate ? 'Доступ к корпорации не подтверждён. Её данные скрыты.' : `Не удалось получить доступ к списку корпораций: ${corpsError.message} Данные скрыты.`}</span><button onClick={() => { loadCorps(); setScreenRevision(r => r + 1) }}>Повторить</button></div>}
        {corp ? <CorpWorkspace key={`${session.mode}:${session.user.id}:${session.user.is_admin}:${corp.id}`} corp={corp} session={session} view={view} navigate={navigate} notify={notify} openSource={() => setSourceOpen(true)} refreshSession={refreshSession} startAuth={startAuth} allCorps={corps} screenRevision={screenRevision} onCorporateDenied={handleCorporateDenied}/> : <>
          <div className="content-heading"><div><div className="breadcrumbs"><span>КОРПОРАТИВНЫЙ ЦЕНТР</span><ChevronRight size={13}/><b>{(ALL_PAGES.find(p => p.id === view)?.label || 'Обзор').toUpperCase()}</b></div><h1>{ALL_PAGES.find(p => p.id === view)?.label || 'Обзор'}</h1><p>Единая корпоративная группа</p></div></div>
          {view === 'characters' ? <Characters session={session} refreshSession={refreshSession} notify={notify} startAuth={startAuth} openSource={() => setSourceOpen(true)}/> : view === 'admin' && session.user.is_admin ? <Admin session={session} corps={corps} notify={notify}/> : view === 'integrations' && session.user.is_admin ? <Integrations session={session} notify={notify}/> : view === 'sources' && session.user.is_admin ? <Sources session={session} corp={null} overview={null} openSource={() => setSourceOpen(true)}/> : <section className="panel"><Empty title={corpsError ? 'Список корпораций недоступен' : 'Корпорация не подключена'} description={corpsError ? 'Проверьте соединение или права и повторите попытку.' : session.user.is_admin ? 'Привяжите персонажа, затем авторизуйте его как корпоративный источник ESI.' : 'Обратитесь к администратору за доступом к корпоративным разделам.'} action={!corpsError && session.user.is_admin && <button className="button button-primary" onClick={() => setSourceOpen(true)}><Plus size={15}/> Подключить источник</button>}/></section>}
        </>}
      </div>
    </main>
    {sourceOpen && <SourceModal session={session} startAuth={startAuth} onClose={() => setSourceOpen(false)} notify={notify}/>}
  </div>
  return <>{body}{toast && <div className={`toast toast-${toast.kind}`} role="status">{toast.kind === 'error' ? <AlertCircle size={17}/> : <Check size={17}/>}<span>{toast.message}</span><button onClick={() => setToast(null)} aria-label="Закрыть уведомление"><X size={15}/></button></div>}</>
}

export default App
