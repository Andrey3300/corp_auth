import React, { useEffect, useMemo, useRef, useState } from 'react'
import { AlertCircle, ChevronRight, Database, LockKeyhole, RefreshCw, ShieldCheck } from 'lucide-react'
import { NamesProvider, RecordList, Value } from './PilotPage'
import { isTemporaryReadError } from './workspaceData'

const invalidRead = () => Object.assign(new Error('Сервер вернул некорректные данные.'), { status: 502 })
const statusText = {
  ok: 'Обновлено', partial: 'История загружается постепенно', waiting: 'Ожидает загрузки',
  no_source: 'Нет источника с нужным разрешением', forbidden: 'ESI отказал в доступе', error: 'Ошибка обновления',
}
const shortDate = value => value ? new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short' }).format(new Date(value * 1000)) : '—'

// This page only reads stored snapshots. It never constructs an ESI path or
// triggers a collection. Each read has an independently checked site permission.
export default function CorporateExtraPage({ corp, api, screenRevision }) {
  const [catalog, setCatalog] = useState(null)
  const [error, setError] = useState('')
  const [category, setCategory] = useState('')
  const [moduleKey, setModuleKey] = useState('')
  const [data, setData] = useState(null)
  const [dataError, setDataError] = useState('')
  const [offset, setOffset] = useState(0)
  const [loading, setLoading] = useState(false)
  const dataRequest = useRef(null)
  const [dataRun, setDataRun] = useState(0)
  const [nameRevision, setNameRevision] = useState(0)
  const namePollCount = useRef(0)
  useEffect(() => {
    let cancelled = false
    let timer
    const controller = new AbortController()
    const schedule = () => { timer = setTimeout(() => { if (!document.hidden) load(); else schedule() }, 30000) }
    const hideCatalog = () => {
      if (cancelled || controller.signal.aborted) return
      dataRequest.current?.controller.abort(); dataRequest.current = null
      setCatalog(null); setData(null); setLoading(false)
    }
    const load = async () => {
      try {
        const value = await api(`/api/corporations/${corp.id}/extended`, { signal: controller.signal, onRefusal: status => {
          hideCatalog()
          if (!cancelled && !controller.signal.aborted) setError(`Ошибка запроса (${status})`)
        } })
        if (!value || !Array.isArray(value.categories) || typeof value.enabled !== 'boolean' ||
            value.categories.some(item => !item || !Array.isArray(item.modules))) throw invalidRead()
        if (!cancelled) { setCatalog(value); setError('') }
      } catch (err) {
        if (!cancelled) {
          if (!isTemporaryReadError(err)) hideCatalog()
          setError(err.message)
        }
      } finally { if (!cancelled) schedule() }
    }
    load()
    return () => { cancelled = true; clearTimeout(timer); controller.abort() }
  }, [api, corp.id, corp.permissions.join(','), screenRevision])
  const sections = useMemo(() => (catalog?.categories || []).filter(item => corp.permissions.includes(item.id)), [catalog, corp.permissions.join(',')])
  useEffect(() => setCategory(current => sections.some(c => c.id === current) ? current : sections[0]?.id || ''), [sections])
  const section = sections.find(c => c.id === category)
  useEffect(() => {
    setModuleKey(current => section?.modules.some(m => m.key === current) ? current : section?.modules[0]?.key || '')
    setData(null); setOffset(0)
  }, [section?.id])
  const selected = section?.modules.find(m => m.key === moduleKey)
  const canLoad = Boolean(selected && selected.last_success && selected.status !== 'forbidden')
  useEffect(() => setDataError(''), [corp.id, category, moduleKey, offset])
  useEffect(() => () => { dataRequest.current?.controller.abort(); dataRequest.current = null }, [])
  useEffect(() => {
    const key = `${corp.id}:${category}:${moduleKey}:${offset}`
    let active = dataRequest.current
    if (active && (active.key !== key || active.api !== api || !canLoad)) {
      active.controller.abort(); dataRequest.current = null; active = null
    }
    setData(current => current && current.moduleKey === moduleKey && current.offset === offset && current.category === category && canLoad ? current : null)
    if (!canLoad || !moduleKey) { setLoading(false); return }
    if (active) { active.dirty = true; return }
    const controller = new AbortController()
    const request = { key, api, controller, dirty: false }
    dataRequest.current = request
    setDataError(''); setLoading(true)
    api(`/api/corporations/${corp.id}/extended/${encodeURIComponent(moduleKey)}?offset=${offset}&limit=50`, {
      signal: controller.signal, onRefusal: status => { if (!controller.signal.aborted) { request.dirty = false; setData(null); setDataError(`Ошибка запроса (${status})`) } },
    }).then(value => {
      if (!value || typeof value !== 'object' || !Object.hasOwn(value, 'items')) throw invalidRead()
      if (!controller.signal.aborted) setData({ ...value, moduleKey, offset, category })
    })
      .catch(err => { if (!controller.signal.aborted) { if (!isTemporaryReadError(err)) { request.dirty = false; setData(null) } setDataError(err.message) } })
      .finally(() => {
        if (!controller.signal.aborted && dataRequest.current === request) {
          dataRequest.current = null; setLoading(false)
          if (request.dirty) setDataRun(v => v + 1)
        }
      })
  }, [api, corp.id, category, moduleKey, offset, selected?.status, selected?.last_success, canLoad, screenRevision, nameRevision, dataRun])
  useEffect(() => { namePollCount.current = 0 }, [corp.id, category, moduleKey, offset])
  useEffect(() => {
    if (!data?.names_pending || !canLoad || loading) return undefined
    const delay = Math.min(120000, 5000 * (2 ** Math.min(namePollCount.current, 5)))
    const timer = setTimeout(() => { if (!document.hidden) { namePollCount.current += 1; setNameRevision(v => v + 1) } }, delay)
    return () => clearTimeout(timer)
  }, [data, canLoad, loading])
  const items = canLoad && data?.moduleKey === moduleKey && data?.offset === offset && data?.category === category && section ? data.items : null
  const initialLoading = loading && items === null
  const problem = selected && selected.status !== 'ok' && selected.status !== 'waiting'
  return <><div className="section-head"><div><div className="eyebrow">ДОПОЛНИТЕЛЬНЫЕ КОРПОРАТИВНЫЕ ДАННЫЕ</div><h2>Расширенные разделы</h2><p>Данные корпорации отдельно от личной страницы пилота.</p></div></div>
    <div className="inline-notice"><ShieldCheck size={17}/><span>Разделы требуют отдельных прав сайта, авторизованного источника и подходящих игровых ролей. Это снимки ESI и наблюдённый архив, не полная история корпорации.</span></div>
    {error && catalog && <p className="pilot-refresh-warning" role="status">Не удалось обновить состояние: {error}. Показаны последние полученные сведения.</p>}
    {!catalog && !error ? <div className="loading-panel"><RefreshCw className="spin" size={20}/> Загружаем состояние…</div> : !catalog ? <div className="pilot-empty"><AlertCircle size={21}/><strong>Данные недоступны</strong><p>{error}</p></div> : !catalog.enabled ? <div className="pilot-empty"><LockKeyhole size={21}/><strong>Расширенные разделы выключены</strong><p>Администратору нужно зарегистрировать дополнительные scope в CCP, проверить защиту и включить CORPORATE_EXTENDED_ENABLED=1 на сервере.</p></div> : !sections.length ? <div className="pilot-empty"><LockKeyhole size={21}/><strong>Нет доступа</strong><p>Администратор может явно назначить категории роли.</p></div> : <NamesProvider names={data?.names}><div className="pilot-data-layout">
      <aside className="pilot-category-nav"><div className="pilot-nav-title">КОРПОРАТИВНЫЕ РАЗДЕЛЫ</div>{sections.map(item => <button key={item.id} className={category === item.id ? 'active' : ''} onClick={() => { if (category !== item.id) { setCategory(item.id); setData(null) } }}><span>{item.label}</span><ChevronRight size={14}/></button>)}</aside>
      <section className="panel pilot-content"><div className="pilot-panel-top"><div><span className="eyebrow">КОРПОРАЦИЯ / {corp.name}</span><h2>{section?.label}</h2><p>{section?.description}</p></div><Database size={21}/></div>
        <div className="pilot-module-tabs">{section?.modules.map(m => <button key={m.key} className={moduleKey === m.key ? 'active' : ''} onClick={() => { if (moduleKey !== m.key) { setData(null); setOffset(0); setModuleKey(m.key) } }}>{m.label}</button>)}</div>
        {selected && <><div className={`pilot-state ${problem ? 'pilot-state-warn' : ''}`}>{problem ? <AlertCircle size={15}/> : <ShieldCheck size={15}/>}<span>{statusText[selected.status] || 'Ожидает загрузки'}{selected.last_success ? ` · последний снимок: ${shortDate(selected.last_success)} (время браузера)` : ''}{selected.last_error ? ` · ${selected.last_error}` : ''}</span></div>
          <p className="pilot-note">{selected.note}{selected.note ? ' ' : ''}Scope: {selected.scope}. {selected.history ? 'Наблюдённые записи сохраняются; полнота истории не гарантируется.' : 'Последний полный снимок.'}</p>
          {initialLoading && <div className="pilot-empty"><RefreshCw className="spin" size={19}/> Загружаем сохранённые сведения…</div>}
          {dataError && (items === null ? <div className="pilot-empty"><AlertCircle size={20}/><strong>Раздел недоступен</strong><p>{dataError}</p></div> : <p className="pilot-refresh-warning" role="status">Не удалось обновить экран: {dataError}. Показан последний полученный снимок.</p>)}
          {!initialLoading && !dataError && !canLoad && <div className="pilot-empty"><LockKeyhole size={21}/><strong>{statusText[selected.status] || 'Данные ещё не получены'}</strong><p>Проверьте scope, роль источника и время следующей синхронизации.</p></div>}
          {!initialLoading && !dataError && canLoad && items === null && <div className="pilot-empty"><Database size={20}/><strong>Данные сейчас недоступны</strong></div>}
          {items !== null && (Array.isArray(items) ? items.length ? <RecordList items={items}/> : <div className="pilot-empty"><strong>В выборке записей нет</strong></div> : <div className="pilot-object"><Value value={items}/></div>)}
          {Array.isArray(items) && Number.isInteger(data?.total) && data.total > 50 && <div className="pilot-pagination"><button className="button button-secondary" disabled={offset === 0} onClick={() => setOffset(v => Math.max(0, v - 50))}>Назад</button><span>{offset + 1}–{Math.min(offset + 50, data.total)} из {data.total}</span><button className="button button-secondary" disabled={offset + 50 >= data.total} onClick={() => setOffset(v => v + 50)}>Дальше</button></div>}
        </>}
      </section>
    </div></NamesProvider>}
  </>
}
