import React, { useEffect, useState } from 'react'
import { AlertCircle, ChevronRight, LoaderCircle, Search } from 'lucide-react'
import { pilotHash } from './pilotRoutes'

// Admin-only, local comparison. It deliberately does not merge website users
// into the ESI roster or imply their last-known corporation is current.
export default function RosterDiagnostics({ api, corpId, query, openPilot, screenRevision }) {
  const [offset, setOffset] = useState(0)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const term = query.trim()
  useEffect(() => {
    if (term.length < 2) { setData(null); setError(''); setLoading(false); return undefined }
    const controller = new AbortController()
    setData(null); setError(''); setLoading(true)
    const timer = setTimeout(() => {
      api(`/api/admin/corporations/${corpId}/roster-search?q=${encodeURIComponent(term)}&offset=${offset}&limit=30`, {
        signal: controller.signal, onRefusal: () => setData(null),
      }).then(value => {
        if (!value || !Array.isArray(value.items) || !Number.isInteger(value.total)) throw new Error('Сервер вернул некорректный результат.')
        value.items.forEach(item => { pilotHash(item.id); if (typeof item.name !== 'string') throw new Error('Некорректный персонаж.') })
        if (!controller.signal.aborted) setData(value)
      }).catch(err => { if (!controller.signal.aborted) { setData(null); setError(err.message) } })
        .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    }, 300)
    return () => { clearTimeout(timer); controller.abort() }
  }, [api, corpId, term, offset, screenRevision])

  if (term.length < 2) return <div className="roster-search-hint"><Search size={15}/><span>Поиск выше проверяет снимок ESI. Введите хотя бы два символа, чтобы администратор также проверил зарегистрированных пользователей сайта.</span></div>
  const statuses = {
    present: ['Есть в снимке ESI', 'green'],
    absent: ['Нет в снимке ESI', 'gold'],
    unknown: ['Снимок не подтверждён', 'muted'],
  }
  const snapshot = data?.snapshot_at ? new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short' }).format(new Date(data.snapshot_at * 1000)) : null
  return <section className="roster-diagnostics" aria-live="polite">
    <div className="roster-diagnostics-head"><strong>Дополнительно: зарегистрированные на сайте</strong><small>Только администратору · не добавляет персонажей в состав</small></div>
    {loading ? <p><LoaderCircle size={15} className="spin"/> Ищем на сайте…</p> : error ? <p role="alert"><AlertCircle size={15}/> {error}</p> : data && <>
      <p>Сравнение с {data.snapshot_complete ? 'последним полным снимком ESI' : 'неподтверждённым снимком'}{snapshot ? ` от ${snapshot} (время браузера)` : ''}. Корпорация ниже — последняя известная сайту, она может устареть.</p>
      {data.items.length ? data.items.map(item => {
        const [label, tone] = statuses[item.roster_status] || statuses.unknown
        return <a className="pilot-directory-row" key={item.id} href={pilotHash(item.id)} onClick={event => {
          if (event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) { event.preventDefault(); openPilot(item.id) }
        }} aria-label={`Страница пилота ${item.name}`}><span className="diagnostic-initial">{item.name.slice(0, 1).toUpperCase()}</span><span><strong>{item.name}</strong><small>#{item.id} · {item.corporation_name || (item.corporation_id ? `Корпорация #${item.corporation_id}` : 'Корпорация не определена')}</small></span><span className={`badge badge-${tone}`}>{label}</span><ChevronRight size={16}/></a>
      }) : <p>На сайте по этому запросу персонажей не найдено.</p>}
      {data.total > 30 && <div className="pilot-pagination"><button className="button button-secondary" disabled={offset === 0} onClick={() => setOffset(value => Math.max(0, value - 30))}>Назад</button><span>{offset + 1}–{Math.min(offset + 30, data.total)} из {data.total}</span><button className="button button-secondary" disabled={offset + 30 >= data.total} onClick={() => setOffset(value => value + 30)}>Дальше</button></div>}
      <p className="roster-diagnostics-foot">Страница персонажа не раскрывает его личные данные без отдельного согласия и разрешения вашей роли.</p>
    </>}
  </section>
}
