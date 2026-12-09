import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { AlertCircle, ArrowLeft, Boxes, CheckCircle2, ChevronDown, ChevronRight, Clock3, Database, LockKeyhole, Mail, RefreshCw, ShieldCheck, Wallet } from 'lucide-react'
import { blueprintQuantity, blueprintRuns, readableType, recordMeta, recordTitle, resolvableField, resolvedName, skinrName, skinrRuns, skinrType, standingName, standingType } from './recordPresentation'
import { corporationTimeline, plainEveTitle, shipNamePresentation } from './pilotPresentation'
import { groupSkills, levelSquareStates, queueTargetLevel, queuedSkillLevel, queuedTargetsByRow, skillLevel, skillName, trainedLevels } from './skillPresentation'
import { formatMoney, isMoneyField } from './moneyPresentation'
import { isTemporaryReadError } from './workspaceData'

const FIELD_LABELS = {
  amount: 'Сумма', balance: 'Баланс', date: 'Дата', description: 'Описание', ref_type: 'Тип операции',
  id: 'ID', item_id: 'ID предмета', type_id: 'Тип предмета', location_id: 'Местоположение',
  location_flag: 'Размещение', location_type: 'Тип местоположения', quantity: 'Количество',
  transaction_id: 'ID сделки', unit_price: 'Цена за единицу', is_buy: 'Покупка',
  client_id: 'Контрагент', first_party_id: 'Первая сторона (ESI)', second_party_id: 'Вторая сторона (ESI)',
  contract_id: 'ID контракта', issuer_id: 'Издатель', assignee_id: 'Получатель',
  date_issued: 'Создан', date_expired: 'Истекает', status: 'Статус', title: 'Название',
  price: 'Цена', reward: 'Награда', collateral: 'Залог', type: 'Тип',
  mail_id: 'ID письма', subject: 'Тема', from: 'Отправитель', timestamp: 'Дата',
  contact_id: 'Контакт', contact_type: 'Тип контакта', standing: 'Отношение', label_ids: 'Метки',
  skills: 'Навыки', skill_id: 'Навык', trained_skill_level: 'Изученный уровень', active_skill_level: 'Активный уровень',
  skillpoints_in_skill: 'Очки навыка', total_sp: 'Всего очков навыков', unallocated_sp: 'Нераспределённые очки',
  queue_position: 'Позиция ESI (от 0)', finished_level: 'Целевой уровень', finish_date: 'Завершение', start_date: 'Начало',
  implant_type_id: 'Имплант', jump_clones: 'Джамп-клоны', implants: 'Импланты',
  solar_system_id: 'Система', station_id: 'Станция', structure_id: 'ID структуры',
  ship_type_id: 'Тип корабля', ship_name: 'Название корабля', ship_item_id: 'ID корабля', online: 'В сети',
  last_login: 'Последний вход', last_logout: 'Последний выход', roles: 'Роли', titles: 'Звания',
  order_id: 'ID ордера', volume_total: 'Объём', volume_remain: 'Осталось', issued: 'Размещён',
  job_id: 'ID работы', activity_id: 'ID деятельности', runs: 'Количество циклов',
  material_efficiency: 'Эффективность материала', time_efficiency: 'Эффективность времени',
  component_id: 'Компонент SKINR', unlimited: 'Без ограничений', remaining: 'Осталось',
  from_id: 'Источник отношения', from_type: 'Тип источника',
  facility_id: 'ID комплекса', product_type_id: 'ID продукта', end_date: 'Завершение',
  loyalty_points: 'Очки лояльности', corporation_id: 'Корпорация', corporation_name: 'Название корпорации',
  record_id: 'ID записи', is_deleted: 'Отметка ESI об удалении',
}

const invalidRead = () => Object.assign(new Error('Сервер вернул некорректные данные.'), { status: 502 })
const statusText = {
  ok: 'Обновлено', partial: 'Данные могут быть неполными', waiting: 'Ожидает загрузки',
  no_consent: 'Нет согласия владельца', no_scope: 'Нет разрешения ESI',
  reauthorize: 'Нужно подтвердить доступ заново', forbidden: 'ESI отказал в доступе', error: 'Ошибка обновления',
}
const shortDate = value => {
  if (!value) return '—'
  const date = typeof value === 'number' ? new Date(value * 1000) : new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short' }).format(date)
}
const prettyKey = key => FIELD_LABELS[key] || key.replaceAll('_', ' ')
const scalar = value => {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'boolean') return value ? 'Да' : 'Нет'
  return String(value)
}
const formatAmount = value => {
  const formatted = formatMoney(value)
  return formatted === '—' ? formatted : `${formatted} ISK`
}

const NamesContext = createContext({})
const TitlesContext = createContext(false)
export function NamesProvider({ names, children }) {
  return <NamesContext.Provider value={names || {}}>{children}</NamesContext.Provider>
}

function NestedArray({ items, field }) {
  const [visible, setVisible] = useState(20)
  if (!items.length) return <span className="pilot-muted">Нет записей</span>
  const objects = items.every(item => item && typeof item === 'object' && !Array.isArray(item))
  if (objects) return <><RecordList items={items.slice(0, visible)}/>{visible < items.length &&
    <button className="text-link" type="button" onClick={() => setVisible(v => v + 20)}>Показать ещё · {items.length - visible}</button>}</>
  return <div className="pilot-nested">{items.slice(0, visible).map((item, index) =>
    <div className="pilot-nested-item" key={index}><Value value={item} field={field === 'implants' ? 'implant_type_id' : field}/></div>)}
    {visible < items.length && <button className="text-link" type="button" onClick={() => setVisible(v => v + 20)}>Показать ещё · {items.length - visible}</button>}</div>
}
function RecordField({ record, field, kind, catalog }) {
  const value = record[field]
  if (kind === 'blueprints' && field === 'quantity') return <span className="pilot-value">{blueprintQuantity(value)}{(value === -1 || value === -2) && <small className="resolved-id"> (код ESI: {value})</small>}</span>
  if (kind === 'blueprints' && field === 'runs') return <span className="pilot-value">{blueprintRuns(record)}{value === -1 && record.quantity === -1 && <small className="resolved-id"> (код ESI: -1)</small>}</span>
  if (kind === 'skinr_components' && field === 'component_id') {
    const name = skinrName(value)
    return <span className="pilot-value">{name || 'Неизвестный компонент SKINR'} <small className="resolved-id">#{scalar(value)}</small></span>
  }
  if (kind === 'skinr_components' && field === 'type') return <span className="pilot-value">{skinrType(value)}{typeof value === 'string' && <small className="resolved-id"> ({value})</small>}</span>
  if (kind === 'skinr_components' && field === 'runs') return <div className="pilot-value">{skinrRuns(value)}
    {value && typeof value === 'object' && <details className="pilot-raw"><summary>Поля ESI</summary><Value value={value}/></details>}
  </div>
  if (kind === 'standings' && field === 'from_id') {
    const name = standingName(record, catalog)
    return <span className="pilot-value">{name || 'Неизвестный источник'} <small className="resolved-id">#{scalar(value)}</small></span>
  }
  if (kind === 'standings' && field === 'from_type') return <span className="pilot-value">{standingType(value)}{typeof value === 'string' && <small className="resolved-id"> ({value})</small>}</span>
  return <Value value={value} field={field} resolveField={resolvableField(field, record)}/>
}
export function Value({ value, field = '', resolveField = true, recordKind = '', catalog = {} }) {
  const names = useContext(NamesContext)
  const formatEveTitle = useContext(TitlesContext)
  if (Array.isArray(value)) return <NestedArray items={value} field={field}/>
  if (value && typeof value === 'object') return <dl className="pilot-fields">{Object.entries(value).map(([key]) =>
    <div key={key}><dt>{prettyKey(key)}</dt><dd><RecordField record={value} field={key} kind={recordKind} catalog={catalog}/></dd></div>)}</dl>
  const name = resolveField ? resolvedName(field, value, names) : ''
  if (name) return <span className="pilot-value">{name} <small className="resolved-id">#{String(value)}</small></span>
  if (field === 'ship_name' && typeof value === 'string') {
    const displayed = shipNamePresentation(value)
    if (displayed.decoded) return <div className="pilot-value">{displayed.text} <small className="resolved-id">возможное декодирование</small><details className="pilot-raw"><summary>Исходный текст ESI</summary><code>{value}</code></details></div>
    return <span className="pilot-value">{value || '—'}</span>
  }
  if (formatEveTitle && (field === 'title' || field === 'name') && typeof value === 'string') {
    const displayed = plainEveTitle(value)
    if (displayed !== value) return <div className="pilot-value">{displayed || '—'}<details className="pilot-raw"><summary>Исходный текст ESI</summary><code>{value}</code></details></div>
  }
  const monetary = isMoneyField(field) ? formatMoney(value) : '—'
  return <span className="pilot-value">{field === 'ref_type' ? readableType(value) : monetary !== '—' ? monetary : scalar(value)}</span>
}
function DetailBlock({ item, actions, onOpen, onVersions, detail, detailBusy, top = false }) {
  const shown = actions.find(option => detail?.kind === option.key && detail.recordId === String(item[option.id_field]))
  return <>{actions.length > 0 && <div className={`pilot-detail-actions${top ? ' pilot-detail-actions-top' : ''}`}>{actions.map(option => <button type="button" key={option.key} disabled={detailBusy || option.available === false} title={option.available === false ? 'Владелец должен заново подтвердить дополнительное разрешение ESI' : undefined} onClick={() => onOpen(item, option)}>{option.label}{option.available === false ? ' · нет разрешения' : ''}</button>)}</div>}
    {shown && <div className="pilot-detail"><strong>{shown.label}</strong>{detail.loading ? <p>Загружаем подробности…</p> : detail.error ? <p>{detail.error}</p> : <>
      {detail.last_success && <small>Получено: {shortDate(detail.last_success)} (время браузера)</small>}
      {detail.last_error && <p>{detail.last_error}</p>}
      {detail.items === null ? <p>Подробности ожидают загрузки или недоступны.</p> : <Value value={detail.items}/>}
      {detail.version_count > 0 && <div className="pilot-detail-versions">
        <p>Ранее сохранённые изменения: {detail.version_count}. Это только версии, полученные сайтом, а не полная история ESI.</p>
        {detail.versions?.map((version, versionIndex) => <details key={versionIndex}><summary>Получено: {shortDate(version.last_success)} (время браузера)</summary><Value value={version.items}/></details>)}
        {detail.versionsError && <p role="alert">{detail.versionsError}</p>}
        {(!detail.versions || detail.nextVersionOffset !== null) && <button type="button" className="text-link" disabled={detailBusy} onClick={() => onVersions(detail.versions ? detail.nextVersionOffset : 0)}>{detail.versionsLoading ? 'Загружаем…' : detail.versions ? 'Показать ещё версии' : 'Показать предыдущие версии'}</button>}
      </div>}</>}
    </div>}</>
}
export function RecordList({ items, details = [], onOpen, onClose, onVersions, detail, detailBusy, formatEveTitles = false, recordKind = '', catalog = {} }) {
  const names = useContext(NamesContext)
  return <TitlesContext.Provider value={formatEveTitles}><div className="pilot-records">{items.map((item, index) => {
    const object = item && typeof item === 'object' && !Array.isArray(item) ? item : null
    const title = recordTitle(item, index, names, formatEveTitles, recordKind, catalog)
    const meta = recordMeta(item, names, recordKind)
    const actions = object ? details.filter(option => item[option.id_field] != null && (!option.when_field || item[option.when_field] === option.when_value)) : []
    const shown = actions.find(option => detail?.kind === option.key && detail.recordId === String(item[option.id_field]))
    const detailBlock = <DetailBlock item={item} actions={actions} onOpen={onOpen} onVersions={onVersions} detail={detail} detailBusy={detailBusy} top={recordKind === 'contracts'}/>
    return <details className="pilot-record" key={`${item?.id ?? item?.item_id ?? item?.transaction_id ?? item?.contact_id ?? index}-${index}`} onToggle={event => {
      if (!event.currentTarget.open && shown) onClose?.()
    }}>
      <summary className="pilot-record-head"><span className="record-glyph"><Boxes size={17}/></span><span className="record-heading"><strong>{title}</strong>{meta && <small>{meta}</small>}</span><span className="record-expand">Подробнее <ChevronDown size={16}/></span></summary>
      <div className="pilot-record-content">{recordKind === 'contracts' && detailBlock}<Value value={item} recordKind={recordKind} catalog={catalog}/>
        {recordKind !== 'contracts' && detailBlock}
      </div>
    </details>
  })}</div></TitlesContext.Provider>
}
function DataObject({ value, details, onOpen, onClose, onVersions, detail, detailBusy }) {
  const field = details?.find(option => option.array_field)?.array_field
  if (field && value && typeof value === 'object' && Array.isArray(value[field])) {
    const other = Object.fromEntries(Object.entries(value).filter(([key]) => key !== field))
    return <>{Object.keys(other).length > 0 && <div className="pilot-object"><Value value={other}/></div>}
      {value[field].length ? <RecordList items={value[field]} details={details} onOpen={onOpen} onClose={onClose} onVersions={onVersions} detail={detail} detailBusy={detailBusy}/> : <div className="pilot-empty"><Boxes size={21}/><strong>В этой выборке записей нет</strong></div>}</>
  }
  if (!field && value && typeof value === 'object' && details?.some(option => value[option.id_field] != null)) {
    const actions = details.filter(option => value[option.id_field] != null && (!option.when_field || value[option.when_field] === option.when_value))
    return <div className="pilot-object"><Value value={value}/>
      {actions.some(option => option.key === 'location_structure') && <p className="pilot-object-hint">Название структуры можно запросить отдельно; ESI может отказать. ID остаётся видимым.</p>}
      <DetailBlock item={value} actions={actions} onOpen={onOpen} onVersions={onVersions} detail={detail} detailBusy={detailBusy}/>
    </div>
  }
  return <div className="pilot-object"><Value value={value}/></div>
}
function SkinrComponents({ value }) {
  const [visible, setVisible] = useState(50)
  const other = Object.fromEntries(Object.entries(value).filter(([key]) => key !== 'licenses'))
  return <>
    <p className="pilot-note">Названия компонентов — из локального справочника SDE от 07.12.2026. Новые или отсутствующие в нём ID остаются неизвестными; циклы показаны по снимку ESI.</p>
    {Object.keys(other).length > 0 && <div className="pilot-object"><Value value={other}/></div>}
    {value.licenses.length ? <><RecordList items={value.licenses.slice(0, visible)} recordKind="skinr_components"/>
      {visible < value.licenses.length && <button className="text-link pilot-more" type="button" onClick={() => setVisible(v => v + 50)}>Показать ещё · {value.licenses.length - visible}</button>}</> :
      <div className="pilot-empty"><Boxes size={21}/><strong>В этой выборке компонентов нет</strong></div>}
  </>
}
function Standings({ items }) {
  const [catalog, setCatalog] = useState(null)
  useEffect(() => {
    // This chunk is a public, static reference index; no snapshot IDs leave the browser.
    let active = true
    import('./pilotdata/standingCatalog.js').then(module => { if (active) setCatalog(module.STANDING_NAMES) }).catch(() => {})
    return () => { active = false }
  }, [])
  return <>
    <p className="pilot-note">Это значения из последнего доступного снимка ESI, а не история изменений. Названия NPC — из локального справочника SDE от 07.12.2026; неизвестные ID не угадываются.</p>
    {items.length ? <RecordList items={items} recordKind="standings" catalog={catalog || {}}/> : <div className="pilot-empty"><Boxes size={21}/><strong>В этой выборке отношений нет</strong></div>}
  </>
}
function CorporationHistory({ items }) {
  const rows = useMemo(() => corporationTimeline(items), [items])
  return <>
    <p className="pilot-timeline-note">При корректных ID порядок записей — по record_id. Вступление — из ESI; предполагаемый выход вычислен по вступлению в следующую полученную корпорацию, а не передан ESI. История может быть неполной или устареть; последний и неоднозначные переходы неизвестны. Время — часовой пояс браузера.</p>
    <div className="pilot-records pilot-timeline">{rows.map(({ record, joinedAt, estimatedExitAt }, index) => <details className="pilot-record" key={`${record?.record_id ?? index}-${index}`}>
      <summary className="pilot-record-head"><span className="record-glyph"><Boxes size={17}/></span><span className="record-heading"><strong>{record?.corporation_name || `Корпорация #${record?.corporation_id ?? '—'}`}</strong>
        <small className="pilot-timeline-dates"><span>Вступление: {joinedAt ? shortDate(joinedAt) : 'неизвестно'}</span><span>Выход: {estimatedExitAt ? `${shortDate(estimatedExitAt)} · по следующей записи` : 'неизвестно'}</span></small>
      </span><span className="record-expand">Подробнее <ChevronDown size={16}/></span></summary>
      <div className="pilot-record-content"><Value value={record}/></div>
    </details>)}</div>
  </>
}

function LevelSquares({ level, target = null, queue = false, observedTargets = [] }) {
  const learned = skillLevel(level), goal = queue ? queueTargetLevel(target) : null
  const learnedText = learned === null ? 'неизвестен' : `${learned} из 5`
  const goalText = goal === null ? 'неизвестен' : `${goal} из 5`
  const displayed = queue ? goal : learned
  const earlier = [...new Set(observedTargets.map(queueTargetLevel))].filter(value => value !== null && value !== goal && (learned === null || value > learned)).sort((a, b) => a - b)
  const label = `Изученный уровень: ${learnedText}${queue ? `; цель очереди: ${goalText}${earlier.length ? `; другие цели очереди на странице: ${earlier.join(', ')}` : ''}` : ''}`
  return <span className={`skill-level${queue ? ' skill-level-target' : ''}`} role="img" aria-label={label}>
    <span className="skill-squares" aria-hidden="true">{levelSquareStates(learned, goal, observedTargets).map((state, index) => <i key={index} className={state}/>)}</span>
    <span className="skill-level-label" aria-hidden="true">{displayed === null ? '—' : displayed}</span>
  </span>
}

function SkillsBrowser({ value, names }) {
  const groups = useMemo(() => groupSkills(value?.skills, names), [value?.skills, names])
  const [group, setGroup] = useState('')
  useEffect(() => setGroup(current => groups.some(item => item.id === current) ? current : groups[0]?.id || ''), [groups])
  const selected = groups.find(item => item.id === group) || groups[0]
  const number = item => typeof item === 'number' && Number.isFinite(item) ? new Intl.NumberFormat('ru-RU').format(item) : '—'
  return <div className="skill-browser">
    <div className="skill-overview"><span>Всего очков навыков <strong>{number(value?.total_sp)}</strong></span><span>Нераспределённые очки <strong>{number(value?.unallocated_sp)}</strong></span></div>
    <p className="skill-legend"><span className="skill-legend-mark"/> Квадраты показывают изученный уровень. Только навыки из сохранённого снимка ESI; названия и группы могут отсутствовать.</p>
    {groups.length ? <div className="skill-layout"><nav className="skill-groups" aria-label="Группы навыков">{groups.map(item => <button type="button" key={item.id} className={selected?.id === item.id ? 'active' : ''} aria-pressed={selected?.id === item.id} onClick={() => setGroup(item.id)}><span>{item.name}</span><small>{item.items.length}</small></button>)}</nav>
      <div className="skill-list"><div className="skill-list-title"><strong>{selected?.name}</strong><span>{selected?.items.length} навыков</span></div>
        {selected?.items.map(({ item, index, name }) => {
          const trained = skillLevel(item?.trained_skill_level), active = skillLevel(item?.active_skill_level)
          return <details className="skill-entry" key={`${item?.skill_id ?? 'unknown'}-${index}`}><summary><span className="skill-entry-name"><strong>{name}</strong>{active !== null && active !== trained && <small>Активный уровень: {active}</small>}</span><LevelSquares level={item?.trained_skill_level}/><ChevronDown size={15}/></summary><div className="skill-entry-details"><Value value={item}/></div></details>
        })}
      </div></div> : <div className="pilot-empty"><strong>В снимке нет навыков</strong></div>}
    <p className="skill-source">Группы: локальный справочник SDE от 25.11.2026; новые навыки могут быть не распознаны.</p>
  </div>
}

function SkillQueue({ items, names, training }) {
  const levels = useMemo(() => trainedLevels(training?.skills), [training?.skills])
  const observedTargets = useMemo(() => queuedTargetsByRow(items), [items])
  return <div className="skill-queue">
    <p className="skill-legend"><span className="skill-legend-mark"/> Заполненный квадрат — изучено по отдельному снимку навыков.</p>
    <p className="skill-legend"><span className="skill-legend-mark target"/> Пустой квадрат с рамкой — уровень из этой или предыдущих строк очереди на странице. Другие уровни не предполагаются; порядок — по позиции ESI.</p>
    <p className="skill-source">{training
      ? `Снимок изученных навыков: ${training.last_success ? `${shortDate(training.last_success)} (время браузера)` : 'время не указано'}${training.status === 'partial' ? ' · неполный' : training.status === 'error' ? ' · последняя сохранённая копия, ошибка обновления' : ''}${training.readError ? ' · не удалось повторно проверить' : ''}. Снимки очереди и навыков могут отличаться по времени; отсутствующий уровень неизвестен.`
      : 'Изученные уровни неизвестны: отдельный снимок навыков или его разрешение недоступны. Цель очереди не считается изученной.'}</p>
    {items.length ? <div className="skill-queue-list">{items.map((item, index) => <details className="skill-entry" key={`${item?.queue_position ?? 'unknown'}-${index}`}><summary>
      <span className="skill-queue-position">{Number.isInteger(item?.queue_position) && item.queue_position >= 0 ? item.queue_position + 1 : '—'}</span>
      <span className="skill-entry-name"><strong>{skillName(item, names)}</strong><small>{item?.finish_date ? `Окончание: ${shortDate(item.finish_date)} (время браузера)` : 'Время окончания не указано'}</small></span>
      <LevelSquares level={queuedSkillLevel(item, levels)} target={item?.finished_level} observedTargets={observedTargets[index]} queue/><ChevronDown size={15}/></summary><div className="skill-entry-details"><Value value={item}/></div></details>)}</div> : <div className="pilot-empty"><strong>В сохранённой очереди записей нет</strong></div>}
  </div>
}

function PublicPilotData({ id, api, csrf }) {
  const [result, setResult] = useState(null)
  const [kind, setKind] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const request = useRef(null)
  useEffect(() => () => request.current?.abort(), [id])
  async function load(nextKind) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setKind(nextKind); setResult(null); setError(''); setLoading(true)
    try {
      const value = await api(`/api/pilots/${id}/public/${nextKind}`, { method: 'POST', csrf, signal: controller.signal,
        onRefusal: () => { if (!controller.signal.aborted) setResult(null) } })
      if (!controller.signal.aborted) setResult(value)
    } catch (err) { if (!controller.signal.aborted) { setResult(null); setError(err.message) } }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }
  return <section className="panel pilot-public"><div className="pilot-public-head"><div><h2>Общедоступные сведения ESI</h2><p>По запросу: биография и история корпораций. Без личных разрешений; данные могут отставать из-за кеша CCP и не подтверждают текущий состав.</p></div><Database size={19}/></div>
    <div className="pilot-public-actions"><button className="button button-secondary" disabled={loading} onClick={() => load('biography')}>Биография</button><button className="button button-secondary" disabled={loading} onClick={() => load('corporation_history')}>История корпораций</button></div>
    {loading && <p className="pilot-public-message"><RefreshCw className="spin" size={15}/> Загружаем сведения…</p>}
    {error && <p className="pilot-public-message" role="alert"><AlertCircle size={15}/> {error}</p>}
    {!loading && result && <><p className="pilot-public-message">{result.status === 'error' ? `Показана старая копия: ${result.last_error || 'обновление недоступно'}.` : 'Получено'} {shortDate(result.last_success)} (время браузера)</p>
      {kind === 'corporation_history' && Array.isArray(result.items) ? result.items.length ? <CorporationHistory items={result.items}/> : <div className="pilot-empty"><strong>ESI не вернул записей</strong></div> : <div className="pilot-object"><Value value={result.items}/></div>}
    </>}
  </section>
}

function Portrait({ id, name }) {
  const [failed, setFailed] = useState(false)
  return <div className="pilot-portrait">{!failed ? <img src={`/api/pilots/${id}/portrait`} alt={`Портрет ${name}`} onError={() => setFailed(true)}/> : <span>{name?.slice(0, 1)?.toUpperCase() || '?'}</span>}</div>
}
function StateLine({ module }) {
  const problem = ['error', 'forbidden', 'no_scope', 'reauthorize', 'no_consent', 'partial'].includes(module?.status)
  return <div className={`pilot-state ${problem ? 'pilot-state-warn' : ''}`}>
    {problem ? <AlertCircle size={15}/> : <CheckCircle2 size={15}/>}<span>{statusText[module?.status] || 'Ожидает загрузки'}
      {module?.last_success ? ` · последний снимок: ${shortDate(module.last_success)} (время браузера)` : ''}
      {module?.last_error ? ` · ${module.last_error}` : ''}
      {module?.next_allowed_at > Date.now() / 1000 && problem ? ` · повтор не раньше ${shortDate(module.next_allowed_at)}` : ''}
    </span></div>
}

export default function PilotPage({ id, session, api, navigate, startAuth, authorizationDisclosure, notify, screenRevision, busy }) {
  const [profile, setProfile] = useState(null)
  const [error, setError] = useState('')
  const [category, setCategory] = useState('')
  const [moduleKey, setModuleKey] = useState('')
  const [dataset, setDataset] = useState(null)
  const [queueTraining, setQueueTraining] = useState(null)
  const [dataError, setDataError] = useState('')
  const [loading, setLoading] = useState(false)
  const dataRequest = useRef(null)
  const trainingRequest = useRef(null)
  const trainingRetryAfter = useRef(0)
  const [dataRun, setDataRun] = useState(0)
  const [offset, setOffset] = useState(0)
  const [journalFilter, setJournalFilter] = useState('all')
  const [mail, setMail] = useState(null)
  const [mailBusy, setMailBusy] = useState(false)
  const [activeMailId, setActiveMailId] = useState('')
  const mailRequest = useRef(null)
  const [detail, setDetail] = useState(null)
  const [detailBusy, setDetailBusy] = useState(false)
  const detailRequest = useRef(null)
  const [detailPollTick, setDetailPollTick] = useState(0)
  const detailPollCount = useRef(0)
  const [revision, setRevision] = useState(0)
  const [nameRevision, setNameRevision] = useState(0)
  const namePollCount = useRef(0)
  const [syncBusy, setSyncBusy] = useState(false)
  const noticesRef = useRef(null)

  function invalidateParentRead() {
    // A detail/mail refusal may mean the viewer lost the parent permission.
    // Discard any earlier in-flight parent response before rechecking access;
    // otherwise a delayed success could briefly restore private data.
    dataRequest.current?.controller.abort(); dataRequest.current = null
    trainingRequest.current?.abort(); trainingRequest.current = null
    setDataset(null); setQueueTraining(null); setLoading(false)
    setRevision(v => v + 1); setDataRun(v => v + 1)
  }

  useEffect(() => {
    // Poll only after the previous local read has completed. A fixed interval
    // used to abort/restart a slow request every 30 seconds indefinitely.
    let cancelled = false
    let timer
    let initialChecks = 0
    let delay = 30000
    const controller = new AbortController()
    const schedule = () => { timer = setTimeout(() => { if (!document.hidden) load(); else schedule() }, delay) }
    const load = async () => {
      delay = 30000
      try {
        const result = await api(`/api/pilots/${id}`, { signal: controller.signal, onRefusal: status => {
          if (!cancelled && !controller.signal.aborted) {
            mailRequest.current?.abort(); detailRequest.current?.abort(); dataRequest.current?.controller.abort(); dataRequest.current = null
            trainingRequest.current?.abort(); trainingRequest.current = null
            setProfile(null); setDataset(null); setQueueTraining(null); setMail(null); setDetail(null)
            setLoading(false); setMailBusy(false); setDetailBusy(false)
            setError(`Ошибка запроса (${status})`)
          }
        } })
        if (!result || typeof result.enabled !== 'boolean' || !result.pilot || !Array.isArray(result.categories) ||
            result.categories.some(item => !item || !Array.isArray(item.modules))) throw invalidRead()
        if (result.worker_enabled && result.categories.some(item => item.modules.some(module => module.status === 'waiting')) && initialChecks < 24) {
          // The first collector pass can finish in seconds; check its local
          // status more often for two minutes, without issuing ESI requests.
          initialChecks += 1; delay = 5000
        }
        if (!cancelled) { setProfile(result); setError('') }
      } catch (err) {
        if (!cancelled) {
          if (!isTemporaryReadError(err)) {
            mailRequest.current?.abort(); detailRequest.current?.abort(); dataRequest.current?.controller.abort(); dataRequest.current = null
            trainingRequest.current?.abort(); trainingRequest.current = null
            setProfile(null); setDataset(null); setQueueTraining(null); setMail(null); setDetail(null)
            setLoading(false); setMailBusy(false); setDetailBusy(false)
          }
          setError(err.message)
        }
      } finally {
        if (!cancelled) schedule()
      }
    }
    load()
    return () => { cancelled = true; clearTimeout(timer); controller.abort() }
  }, [id, api, revision, screenRevision])

  useEffect(() => {
    if (!profile) return
    setCategory(current => profile.categories.some(c => c.id === current) ? current : profile.categories[0]?.id || '')
  }, [profile])
  const selectedCategory = profile?.categories.find(c => c.id === category)
  useEffect(() => {
    setModuleKey(current => selectedCategory?.modules.some(m => m.key === current) ? current : selectedCategory?.modules[0]?.key || '')
    setOffset(0); setMail(null)
  }, [selectedCategory?.id])
  const selected = selectedCategory?.modules.find(m => m.key === moduleKey)
  const activeFilter = moduleKey === 'journal' ? journalFilter : 'all'
  const canLoad = Boolean(selected && (selected.status === 'ok' || selected.status === 'partial' || (selected.status === 'error' && selected.last_success)))
  useEffect(() => setDataError(''), [id, category, moduleKey, offset, activeFilter])
  useEffect(() => () => { dataRequest.current?.controller.abort(); dataRequest.current = null }, [])
  useEffect(() => {
    // One request per selection at a time. If another refresh is requested,
    // finish the in-flight read before checking again rather than aborting a
    // slow read every time the profile changes.
    const key = `${id}:${category}:${moduleKey}:${offset}:${activeFilter}`
    let active = dataRequest.current
    if (active && (active.key !== key || active.api !== api || !canLoad)) {
      active.controller.abort(); dataRequest.current = null; active = null
    }
    setDataset(current => current && current.category === category && current.moduleKey === moduleKey && current.offset === offset && current.activeFilter === activeFilter && canLoad ? current : null)
    if (!canLoad || !moduleKey) { setLoading(false); return }
    if (active) { active.dirty = true; return }
    const controller = new AbortController()
    const request = { key, api, controller, dirty: false }
    dataRequest.current = request
    setDataError(''); setLoading(true)
    const filterQuery = moduleKey === 'journal' ? `&journal_filter=${encodeURIComponent(activeFilter)}` : ''
    api(`/api/pilots/${id}/data/${moduleKey}?offset=${offset}&limit=50${filterQuery}`, { signal: controller.signal, onRefusal: status => {
      if (!controller.signal.aborted) {
        request.dirty = false
        mailRequest.current?.abort(); detailRequest.current?.abort(); trainingRequest.current?.abort(); trainingRequest.current = null
        setDataset(null); setQueueTraining(null); setMail(null); setDetail(null); setMailBusy(false); setDetailBusy(false)
        setDataError(`Ошибка запроса (${status})`)
      }
    } }).then(data => {
      if (!data || typeof data !== 'object' || !Object.hasOwn(data, 'items') ||
          (moduleKey === 'journal' && data.items !== null && data.journal_filter !== activeFilter)) throw invalidRead()
      if (!controller.signal.aborted) setDataset({ ...data, category, moduleKey, offset, activeFilter })
    }).catch(err => {
      if (!controller.signal.aborted) {
        if (!isTemporaryReadError(err)) {
          request.dirty = false
          mailRequest.current?.abort(); detailRequest.current?.abort(); trainingRequest.current?.abort(); trainingRequest.current = null
          setDataset(null); setQueueTraining(null); setMail(null); setDetail(null); setMailBusy(false); setDetailBusy(false)
        }
        setDataError(err.message)
      }
    }).finally(() => {
      if (!controller.signal.aborted && dataRequest.current === request) {
        dataRequest.current = null
        setLoading(false)
        if (request.dirty) setDataRun(v => v + 1)
      }
    })
  }, [id, api, category, moduleKey, offset, activeFilter, selected?.status, selected?.last_success, canLoad, screenRevision, nameRevision, dataRun])

  useEffect(() => {
    setMail(null); setActiveMailId(''); setDetail(null)
    setMailBusy(false); setDetailBusy(false); namePollCount.current = 0
    return () => {
      // Never show late responses after switching the character or module.
      mailRequest.current?.abort(); detailRequest.current?.abort()
    }
  }, [id, category, moduleKey, offset, activeFilter])

  useEffect(() => {
    // Name lookups run independently on the server. Refresh only after the
    // preceding read completes and back off if ESI is slow or unavailable.
    if (!dataset?.names_pending || !canLoad || loading) return undefined
    const delay = Math.min(120000, 5000 * (2 ** Math.min(namePollCount.current, 5)))
    const timer = setTimeout(() => { if (!document.hidden) { namePollCount.current += 1; setNameRevision(v => v + 1) } }, delay)
    return () => clearTimeout(timer)
  }, [dataset, canLoad, loading])

  useEffect(() => { detailPollCount.current = 0 }, [id, category, moduleKey, detail?.kind, detail?.recordId])
  useEffect(() => {
    // Check an open detail locally after a background refresh or name lookup.
    // This GET never contacts ESI; it hides a detail if ESI later denied it.
    if (!detail || detail.loading || detail.error) return undefined
    const { kind, recordId } = detail
    const controller = new AbortController()
    // Even an initially fresh detail can later be refused by an independent
    // collector. Periodically revalidate it locally while it remains open.
    const delay = detail.refresh_pending || detail.names_pending
      ? Math.min(120000, 5000 * (2 ** Math.min(detailPollCount.current, 5))) : 60000
    const timer = setTimeout(async () => {
      if (document.hidden) return
      detailPollCount.current += 1
      try {
        const value = await api(`/api/pilots/${id}/details/${kind}/${encodeURIComponent(recordId)}/cached`, {
          signal: controller.signal,
          onRefusal: () => { if (!controller.signal.aborted) { setDetail(null); invalidateParentRead() } },
        })
        if (!controller.signal.aborted) setDetail(current => current?.kind === kind && current.recordId === recordId
          ? { ...current, ...value, kind, recordId, versions: value.version_count ? current.versions : undefined } : current)
      } catch (err) {
        if (!controller.signal.aborted) {
          if (!isTemporaryReadError(err)) { trainingRequest.current?.abort(); trainingRequest.current = null; setQueueTraining(null); setDetail(null); setDataset(null) }
          else setDetail(current => current?.kind === kind && current.recordId === recordId
            ? { ...current, last_error: `Не удалось проверить обновление: ${err.message}` } : current)
        }
      } finally { if (!controller.signal.aborted) setDetailPollTick(v => v + 1) }
    }, delay)
    return () => { clearTimeout(timer); controller.abort() }
  }, [api, id, detail?.kind, detail?.recordId, detail?.loading, detail?.error, detail?.refresh_pending, detail?.names_pending, detailPollTick, screenRevision])

  const selectedItems = canLoad && dataset?.category === category && dataset?.moduleKey === moduleKey && dataset?.offset === offset && dataset?.activeFilter === activeFilter ? dataset.items : null
  const initialLoading = loading && selectedItems === null
  const currentNames = { ...(dataset?.names || {}), ...(detail?.names || {}) }
  const showMail = moduleKey === 'mail' && Array.isArray(selectedItems)
  const showSkills = moduleKey === 'skills' && selectedItems && !Array.isArray(selectedItems) && Array.isArray(selectedItems.skills)
  const showSkillQueue = moduleKey === 'skillqueue' && Array.isArray(selectedItems)
  const showSkinrComponents = moduleKey === 'skinr_components' && selectedItems && !Array.isArray(selectedItems) && Array.isArray(selectedItems.licenses)
  const showStandings = moduleKey === 'standings' && Array.isArray(selectedItems)
  const skillsModule = selectedCategory?.modules.find(item => item.key === 'skills')
  const skillsCanLoad = Boolean(skillsModule && (skillsModule.status === 'ok' || skillsModule.status === 'partial' || (skillsModule.status === 'error' && skillsModule.last_success)))
  const canPage = Array.isArray(selectedItems) && Number.isInteger(dataset?.total)
  const backPage = profile?.pilot?.owned ? 'characters' : 'pilots'
  const label = profile?.pilot?.name || `Пилот #${id}`
  const initials = useMemo(() => label.split(/\s+/).map(x => x[0]).slice(0, 2).join(''), [label])
  const needsAttention = Boolean(error || (profile?.enabled && (profile.worker_enabled === false || profile.worker_error ||
    profile.authorization_diagnostic || profile.legacy_sharing || (profile.pilot.owned && (!profile.authorized ||
      (profile.sharing_state && profile.sharing_state !== 'ready'))))))

  useEffect(() => {
    // Skills and the queue have separate ESI scopes. Read skills through their
    // normal authorized endpoint; never infer a trained level from the queue.
    // Revalidate without clearing good data while a slow read is in flight.
    if (!showSkillQueue || !skillsCanLoad) { setQueueTraining(null); return undefined }
    let cancelled = false, timer, controller
    const schedule = (delay = 30000) => { timer = setTimeout(() => { if (!document.hidden) load(); else schedule() }, delay) }
    const load = async () => {
      controller = new AbortController()
      trainingRequest.current = controller
      try {
        const result = await api(`/api/pilots/${id}/data/skills?offset=0&limit=50`, {
          signal: controller.signal,
          onRefusal: status => {
            if (!cancelled && !controller.signal.aborted) {
              setQueueTraining(null)
              if (status === 403 || status === 404) {
                // A refusal can mean only the skills scope was withdrawn, but
                // it can also signal loss of the shared category or consent.
                // Discard an older queue read and check it again immediately.
                // Back off the independent skills read so a persistent refusal
                // cannot cause an immediate queue/skills request loop.
                trainingRetryAfter.current = Date.now() + 30000
                invalidateParentRead()
              }
            }
          },
        })
        if (!cancelled && !controller.signal.aborted) {
          const usable = result && ['ok', 'partial', 'error'].includes(result.status) &&
            (result.status !== 'error' || result.last_success) && result.items &&
            !Array.isArray(result.items) && Array.isArray(result.items.skills)
          setQueueTraining(usable ? { id: String(id), skills: result.items.skills, status: result.status, last_success: result.last_success } : null)
        }
      } catch (err) {
        if (!cancelled && !controller.signal.aborted) {
          if (isTemporaryReadError(err)) setQueueTraining(current => current?.id === String(id) ? { ...current, readError: true } : null)
          else setQueueTraining(null)
        }
      } finally {
        if (trainingRequest.current === controller) trainingRequest.current = null
        if (!cancelled && !controller.signal.aborted) schedule()
      }
    }
    const delay = Math.max(0, trainingRetryAfter.current - Date.now())
    if (delay) schedule(delay); else load()
    return () => { cancelled = true; clearTimeout(timer); controller?.abort(); if (trainingRequest.current === controller) trainingRequest.current = null }
  }, [api, id, category, moduleKey, showSkillQueue, skillsCanLoad, skillsModule?.status, skillsModule?.last_success, screenRevision])

  function changeJournalFilter(next) {
    if (next === journalFilter) return
    // A late response from the previous filter must never appear under the new one.
    dataRequest.current?.controller.abort(); dataRequest.current = null
    setDataset(null); setDataError(''); setOffset(0); setJournalFilter(next)
  }
  async function refresh() {
    setSyncBusy(true)
    try {
      const result = await api(`/api/me/characters/${id}/personal/sync`, { method: 'POST', csrf: session.csrf })
      notify(result.message); setTimeout(() => setRevision(v => v + 1), 1200)
    } catch (err) { notify(err.message, 'error') } finally { setSyncBusy(false) }
  }
  async function stop() {
    if (!window.confirm('Остановить личную синхронизацию и удалить из рабочей базы снимки, архив и письма? Резервные копии не изменятся. Доступ в CCP отзывается отдельно и может затронуть корпоративный источник.')) return
    mailRequest.current?.abort(); detailRequest.current?.abort(); dataRequest.current?.controller.abort(); dataRequest.current = null
    trainingRequest.current?.abort(); trainingRequest.current = null
    setDataset(null); setQueueTraining(null); setMail(null); setDetail(null); setLoading(false); setMailBusy(false); setDetailBusy(false)
    try {
      const result = await api(`/api/me/characters/${id}/personal`, { method: 'DELETE', csrf: session.csrf })
      setDataset(null); setMail(null); setDetail(null); setRevision(v => v + 1); notify(result.message)
    } catch (err) { notify(err.message, 'error'); setNameRevision(v => v + 1) }
  }
  function closeDetail() {
    detailRequest.current?.abort()
    setDetail(null); setDetailBusy(false)
  }
  async function openDetail(item, option) {
    const recordId = String(item[option.id_field])
    detailRequest.current?.abort()
    const controller = new AbortController()
    detailRequest.current = controller
    setDetail({ kind: option.key, recordId, loading: true }); setDetailBusy(true)
    try {
      const value = await api(`/api/pilots/${id}/details/${option.key}/${encodeURIComponent(recordId)}`, {
        method: 'POST', csrf: session.csrf, signal: controller.signal,
        onRefusal: () => { if (!controller.signal.aborted) { setDetail(null); invalidateParentRead() } },
      })
      if (!controller.signal.aborted) setDetail({ ...value, kind: option.key, recordId })
    } catch (err) {
      if (!controller.signal.aborted) { setDetail({ kind: option.key, recordId, error: err.message }); notify(err.message, 'error') }
    } finally { if (!controller.signal.aborted) setDetailBusy(false) }
  }
  async function openVersions(offset) {
    const kind = detail?.kind, recordId = detail?.recordId
    if (!kind || !recordId || !Number.isInteger(offset)) return
    detailRequest.current?.abort()
    const controller = new AbortController()
    detailRequest.current = controller
    setDetail(current => current && { ...current, versionsLoading: true, versionsError: '' })
    setDetailBusy(true)
    try {
      const value = await api(`/api/pilots/${id}/details/${kind}/${encodeURIComponent(recordId)}/versions?offset=${offset}&limit=5`, {
        signal: controller.signal,
        onRefusal: () => { if (!controller.signal.aborted) { setDetail(null); invalidateParentRead() } },
      })
      if (!controller.signal.aborted) setDetail(current => current?.kind === kind && current.recordId === recordId ? {
        ...current, versions: offset ? [...(current.versions || []), ...value.items] : value.items,
        nextVersionOffset: value.next_offset, versionsLoading: false, versionsError: '',
      } : current)
    } catch (err) {
      if (!controller.signal.aborted) setDetail(current => current?.kind === kind && current.recordId === recordId
        ? { ...current, versionsLoading: false, versionsError: err.message } : current)
    } finally { if (!controller.signal.aborted) setDetailBusy(false) }
  }
  async function openMail(item) {
    mailRequest.current?.abort()
    const controller = new AbortController()
    mailRequest.current = controller
    setMail(null); setActiveMailId(String(item.mail_id)); setMailBusy(true)
    try {
      const value = await api(`/api/pilots/${id}/mail/${item.mail_id}`, { method: 'POST', csrf: session.csrf, signal: controller.signal,
        onRefusal: () => { if (!controller.signal.aborted) { setMail(null); invalidateParentRead() } } })
      if (!controller.signal.aborted) setMail({ ...value, header: item })
    } catch (err) { if (!controller.signal.aborted) notify(err.message, 'error') }
    finally { if (!controller.signal.aborted) setMailBusy(false) }
  }

  if (!profile && !error) return <div className="pilot-loading"><RefreshCw size={18} className="spin"/> Загружаем страницу пилота…</div>
  if (!profile) return <div className="pilot-unavailable"><LockKeyhole size={26}/><h2>Пилот недоступен</h2><p>{error}</p><button className="button button-secondary" onClick={() => navigate('characters')}><ArrowLeft size={15}/> Назад</button></div>
  return <div className="pilot-page">
    <div className="pilot-breadcrumb"><button onClick={() => navigate(backPage)}><ArrowLeft size={14}/> {profile.pilot.owned ? 'Мои персонажи' : 'Доступные пилоты'}</button><ChevronRight size={14}/><span>ПИЛОТ / {id}</span></div>
    <section className="pilot-hero"><Portrait key={id} id={id} name={label}/><div className="pilot-identity"><span className="eyebrow">ЛИЧНОЕ ДЕЛО / {initials}</span><h1>{label}</h1><p>{profile.pilot.corporation_name || 'Корпорация не определена'} <span>·</span> <span className="mono">#{id}</span></p><div className="pilot-meta"><span><span className="status-dot"/> {profile.pilot.linked ? 'Подключён к платформе' : 'Не подключён к платформе'}</span><span><ShieldCheck size={14}/> Только чтение ESI</span></div></div><span className="pilot-hero-code">PERSONNEL / {id}</span></section>
    <div className="pilot-summary"><div><span>ДОСТУП</span><strong>{profile.pilot.owned ? 'Владелец' : profile.access_type === 'admin' ? 'Superadmin' : profile.categories.length ? 'По назначенной роли' : profile.pilot.site_identity_only ? 'Только данные сайта' : 'Только данные состава'}</strong></div><div><span>РАЗДЕЛЫ</span><strong>{profile.categories.length}</strong></div><div><span>ОБНОВЛЕНИЕ</span><strong>{needsAttention ? 'Требует внимания' : 'По кешу ESI'}</strong>{(needsAttention || (profile.enabled && profile.pilot.owned)) && <button type="button" className="pilot-notices-link" onClick={() => { noticesRef.current?.scrollIntoView({ block: 'start' }); noticesRef.current?.focus({ preventScroll: true }) }}>{needsAttention ? (profile.pilot.owned ? 'Предупреждения и управление ↓' : 'Предупреждения ↓') : 'Управление и разрешения ↓'}</button>}</div></div>
    {!profile.enabled ? <div className="pilot-notice"><LockKeyhole size={18}/><div><strong>Личные разделы ещё не включены</strong><p>Администратор должен подготовить разрешения CCP и защиту доступа перед включением. Корпоративные данные при этом не меняются.</p></div></div> : <>
      {!profile.categories.length ? <div className="pilot-empty"><LockKeyhole size={22}/><strong>Личные разделы недоступны</strong><p>Нужно действующее согласие пилота в CCP. Для назначенной роли также необходимы права на категории и подходящая область. Посмотрите сообщения ниже или обратитесь к Superadmin.</p></div> : <NamesProvider names={currentNames}><div className="pilot-data-layout">
        <aside className="pilot-category-nav"><div className="pilot-nav-title">РАЗДЕЛЫ ПИЛОТА</div>{profile.categories.map(item => <button key={item.id} className={category === item.id ? 'active' : ''} onClick={() => { if (category !== item.id) { setCategory(item.id); setDataset(null); setMail(null) } }}><span>{item.label}</span><ChevronRight size={14}/></button>)}</aside>
        <section className="panel pilot-content"><div className="pilot-panel-top"><div><span className="eyebrow">ЛИЧНЫЕ ДАННЫЕ / {category.replace('pilot_', '').toUpperCase()}</span><h2>{selectedCategory?.label}</h2><p>Снимки ESI · только чтение</p></div><Database size={21}/></div>
          <div className="pilot-module-tabs">{selectedCategory?.modules.map(item => <button key={item.key} className={moduleKey === item.key ? 'active' : ''} onClick={() => { if (moduleKey !== item.key) { setDataset(null); setMail(null); setOffset(0); setModuleKey(item.key) } }}>{item.label}</button>)}</div>
          {selected && <><StateLine module={selected}/>{selected.note && <p className="pilot-note">{selected.note}</p>}
            {moduleKey === 'journal' && <div className="pilot-journal-filter"><label htmlFor="pilot-journal-filter">Операции журнала</label><select id="pilot-journal-filter" className="input" value={journalFilter} onChange={event => changeJournalFilter(event.target.value)}>
              <option value="all">Все операции</option><option value="donations">Переводы игроков · player_donation</option><option value="corporate_transfers">Операции с корпорацией</option><option value="bounty">Bounty и связанные операции</option><option value="without_bounty">Без bounty</option>
            </select><p>Фильтр действует по всему сохранённому архиву, не только по текущей странице. Переводы игроков — только тип player_donation; корпоративные операции — corporation_payment и corporation_account_withdrawal/deposit. Тип записи не устанавливает личность или намерения сторон. Архив ESI может быть неполным.</p></div>}
            {initialLoading && <div className="pilot-empty"><RefreshCw className="spin" size={19}/><span>Загружаем сохранённые сведения…</span></div>}
            {dataError && (selectedItems === null ? <div className="pilot-empty"><AlertCircle size={20}/><strong>Раздел недоступен</strong><p>{dataError}</p></div> : <p className="pilot-refresh-warning" role="status">Не удалось обновить экран: {dataError}. Показан последний полученный снимок.</p>)}
            {!initialLoading && !dataError && !canLoad && <div className="pilot-empty"><LockKeyhole size={21}/><strong>{statusText[selected.status] || 'Данные ещё не получены'}</strong><p>{selected.status === 'waiting' ? 'Фоновая загрузка выполняется постепенно и соблюдает кеш ESI.' : 'Данные не отображаются без действующего разрешения и согласия.'}</p></div>}
            {!initialLoading && !dataError && canLoad && selectedItems === null && <div className="pilot-empty"><Database size={21}/><strong>Данные ещё не получены</strong><p>Проверьте состояние синхронизации выше.</p></div>}
            {selectedItems !== null && moduleKey === 'wallet' && <div className="pilot-balance"><Wallet size={20}/><span>ЛИЧНЫЙ БАЛАНС</span><strong>{formatAmount(selectedItems)}</strong><small>По последней полученной выборке ESI</small></div>}
            {showMail && <div className="pilot-mail-list">{selectedItems.length ? selectedItems.map(item => <details className="pilot-mail-entry" name="pilot-mail" key={item.mail_id} onToggle={event => {
              if (event.currentTarget.open && !(mail?.header?.mail_id === item.mail_id && !mailBusy)) openMail(item)
            }}><summary className="pilot-mail-row"><span className="pilot-mail-icon"><Mail size={17}/></span><span><strong>{item.subject || 'Без темы'}</strong><small>От {resolvedName('from', item.from, currentNames) || `#${item.from || '—'}`} · {shortDate(item.timestamp)}</small></span><ChevronDown size={16}/></summary>
              <div className="pilot-mail-view">{mailBusy && activeMailId === String(item.mail_id) ? <span>Загружаем письмо…</span> : mail && String(mail.header?.mail_id) === String(item.mail_id) ? <><strong>{mail.subject || 'Без темы'}</strong><p>{mail.body || 'Нет текста'}</p><details className="mail-source"><summary>Сведения о письме и получателях</summary><Value value={{ ...mail.header, ...mail.metadata }}/></details>{mail.body_source && <details className="mail-source"><summary>Исходный текст EVE (без выполнения HTML)</summary><pre>{mail.body_source}</pre></details>}{mail.truncated && <small>Текст письма сокращён.</small>}</> : <span>Откройте письмо для чтения. Это не отмечает его прочитанным в игре.</span>}</div>
            </details>) : <div className="pilot-empty"><Mail size={21}/><strong>Писем в выборке нет</strong></div>}</div>}

            {showSkills && <SkillsBrowser value={selectedItems} names={currentNames}/>}
            {showSkillQueue && <SkillQueue items={selectedItems} names={currentNames} training={skillsCanLoad && queueTraining?.id === String(id) ? queueTraining : null}/>}
            {showSkinrComponents && <SkinrComponents value={selectedItems}/>}
            {showStandings && <Standings items={selectedItems}/>}
            {moduleKey !== 'wallet' && !showMail && !showSkills && !showSkillQueue && !showSkinrComponents && !showStandings && selectedItems !== null && (Array.isArray(selectedItems) ? selectedItems.length ? <RecordList items={selectedItems} details={selected.details || []} onOpen={openDetail} onClose={closeDetail} onVersions={openVersions} detail={detail} detailBusy={detailBusy} recordKind={moduleKey} formatEveTitles={moduleKey === 'titles'}/> : <div className="pilot-empty"><Boxes size={21}/><strong>В этой выборке записей нет</strong></div> : <DataObject value={selectedItems} details={selected.details || []} onOpen={openDetail} onClose={closeDetail} onVersions={openVersions} detail={detail} detailBusy={detailBusy}/>)}
            {canPage && <div className="pilot-pagination"><button className="button button-secondary" disabled={offset === 0} onClick={() => setOffset(v => Math.max(0, v - 50))}>Назад</button><span>{dataset.total ? `${offset + 1}–${Math.min(offset + 50, dataset.total)} из ${dataset.total}` : '0 записей'}{!dataset.complete ? ' · выборка неполная' : ''}</span><button className="button button-secondary" disabled={offset + 50 >= dataset.total} onClick={() => setOffset(v => v + 50)}>Дальше</button></div>}
          </>}
        </section></div></NamesProvider>}
    </>}
    <PublicPilotData key={id} id={id} api={api} csrf={session.csrf}/>
    <div ref={noticesRef} className="pilot-support" role="region" aria-label="Сведения и управление личными данными" tabIndex={-1}>
    {error && <div className="inline-notice error-notice" role="alert"><AlertCircle size={16}/><span>Не удалось обновить страницу: {error}. Показаны ранее полученные сведения.</span></div>}
    {profile.enabled && <>
      <div className="pilot-notice"><ShieldCheck size={18}/><div><strong>Данные принадлежат этому пилоту</strong><p>После согласия в CCP личные категории доступны владельцу, Superadmin и назначенным ролям в пределах их прав. Кандидату не обязательно состоять в корпорации. Само наличие в составе доступ к личным данным не даёт.</p></div></div>
      {profile.worker_enabled === false && <div className="inline-notice error-notice"><AlertCircle size={16}/><span>Фоновый сбор отключён на сервере. Администратору нужно включить фоновый процесс и перезапустить КОРПУС; сохранённые снимки могут оставаться доступными.</span></div>}
      {profile.worker_error && <div className="inline-notice error-notice"><AlertCircle size={16}/><span>Не удалось выполнить фоновую обработку. Работник повторит попытку; сохранённые данные не удалены. Если сообщение не исчезает, обратитесь к администратору сервера.</span></div>}
      {profile.pilot.owned && authorizationDisclosure}
      {profile.pilot.owned && <div className="pilot-actions"><button className="button button-secondary" onClick={() => startAuth('link')} disabled={busy}><ShieldCheck size={15}/> {profile.authorized ? 'Повторить авторизацию CCP' : 'Войти в CCP с разрешениями'}</button>{profile.authorized && <><button className="button button-secondary" disabled={syncBusy} onClick={refresh}><RefreshCw size={15}/> Проверить обновление</button><button className="text-link danger-link" onClick={stop}>Отключить и удалить личные данные</button></>}</div>}
      {profile.pilot.owned && !profile.authorized && <p className="pilot-helper">При обычном входе или привязке выберите этого персонажа в CCP и подтвердите указанные разрешения. Отдельное согласие на сайте для сбора не требуется.</p>}
      {profile.pilot.owned && profile.authorized && profile.legacy_sharing && <div className="inline-notice error-notice"><AlertCircle size={16}/><span>Согласие получено по прежним условиям. Чтобы Superadmin и роли для кандидатов получили доступ по новым условиям, при следующем обычном входе выберите этого персонажа и подтвердите разрешения в CCP. Сохранённые данные не удаляются.</span></div>}
      {profile.pilot.owned && profile.authorized && profile.sharing_state && profile.sharing_state !== 'ready' && <div className="inline-notice error-notice"><AlertCircle size={16}/><span>{profile.sharing_state === 'changed' ? 'Корпорация изменилась. Прежний доступ по ролям корпорации приостановлен.' : profile.sharing_state === 'stale' ? 'Недавно подтвердить корпорацию не удалось. Прежний доступ по ролям корпорации приостановлен до проверки ESI.' : 'При согласии не удалось подтвердить корпорацию. Прежний доступ по ролям корпорации пока закрыт.'}</span></div>}
      {profile.authorization_diagnostic && <div className="inline-notice error-notice"><AlertCircle size={16}/><span>{profile.authorization_diagnostic === 'legacy_policy' ? 'Согласие этого пилота получено по прежним условиям. Полный доступ Superadmin и проверка кандидата появятся после обычного повторного входа пилота в CCP с новыми условиями.' : profile.authorization_diagnostic === 'reauthorize' ? 'Личная авторизация недействительна. Пилоту нужно снова войти через CCP и подтвердить разрешения.' : 'В КОРПУСЕ нет сохранённой личной авторизации этого пилота. Для доступа нужен обычный вход или привязка через CCP с полным набором разрешений.'}</span></div>}
    </>}
    </div>
    <div className="subtle-footnote"><Clock3 size={13}/><span>Снимки обновляются в фоне. Доступная история и полнота зависят от ESI; отзыв в CCP может обнаружиться не сразу.</span></div>
  </div>
}
