// src/pages/DGRReports/DGRReports.jsx
//
// Generation reports — the plant's DGR parameter sheet, daily, monthly and
// yearly.
//
// The page is one table: every tag the archive carries, laid across the page,
// with one row for a day, a row for each archived day of a month, and twelve
// rows for a year. That is how the plant reads a DGR, and it is the only thing
// this page shows — the per-inverter summary tables and the KPI tiles that
// used to sit above it were removed at the plant's request.
//
// Figures come from /api/v1/generation/sheet, which counts the archive in one
// place, so a day, a month and a year cannot disagree. Nothing is invented: a
// tag that wrote nothing for a period shows a dash, never a zero, because a
// plant that generated nothing and a plant nobody was watching look identical
// in a total and only one of them is a problem.
//
// The backend still works out whether a period is short or the export meter
// disagrees, and still sends it on every row as `quality` and `note`. The page
// deliberately does not render those — see the commit that removed the marks —
// but they are there to show again if the plant ever wants them back.

import React from 'react'
import { MdFileDownload } from 'react-icons/md'
import { PageHeader, FormRow, FormGroup, Spinner } from '../../components/Common'
import { useFetch } from '../../hooks/useFetch'
// Note: `api` unwraps responses (api.js:18 - `res => res.data`), so every call
// below resolves to the report body itself, not to an axios response.
import {
  fetchGenerationYears, fetchGenerationMonths,
  fetchDailySheet, fetchMonthlySheet, fetchYearlySheet,
  saveDailySheetExcel, saveMonthlySheetExcel, saveYearlySheetExcel,
} from '../../services/api'

const VIEWS = [
  { key: 'daily',   label: 'Daily' },
  { key: 'monthly', label: 'Monthly' },
  { key: 'yearly',  label: 'Yearly' },
]

// The historian writes a row a minute, so the daily sheet is worth re-reading
// about that often. A month or a year moves by one row in the same time, so
// they are read less and still never more than five minutes behind.
const REFRESH = { DAILY: 60_000, PERIOD: 300_000 }

function Message({ busy, error, empty }) {
  if (busy) return <div className="flex items-center gap-2 py-8 justify-center text-ge-text3"><Spinner /> Reading the archive…</div>
  if (error) return <div className="py-8 text-center text-ge-danger text-[12px]">{error}</div>
  if (empty) return <div className="py-8 text-center text-ge-text3 text-[12px]">Nothing archived for this period.</div>
  return null
}

export default function DGRReports() {
  const [view, setView] = React.useState('daily')
  const [years, setYears] = React.useState([])
  const [months, setMonths] = React.useState([])

  const [date, setDate] = React.useState('')          // '' → the newest archived day
  const [year, setYear] = React.useState(null)
  const [month, setMonth] = React.useState(null)

  // Which years the archive actually holds, and which months of the chosen
  // year. Offering a period the plant has no data for would be inviting an
  // empty sheet, so the dropdowns are built from the archive, newest first,
  // and open on the newest - the month and year a plant wants on opening.
  React.useEffect(() => {
    let dropped = false
    fetchGenerationYears()
      .then(res => {
        if (dropped) return
        const list = res?.years ?? []
        setYears(list)
        setYear(y => y ?? list[list.length - 1] ?? null)
      })
      .catch(() => { if (!dropped) setYears([]) })
    return () => { dropped = true }
  }, [])

  React.useEffect(() => {
    if (!year) return
    let dropped = false
    fetchGenerationMonths(year)
      .then(res => {
        if (dropped) return
        const list = res?.months ?? []
        setMonths(list)
        // Keep the chosen month if that year has it; otherwise its newest.
        setMonth(m => (list.some(x => x.month === m) ? m
          : list[list.length - 1]?.month ?? null))
      })
      .catch(() => { if (!dropped) setMonths([]) })
    return () => { dropped = true }
  }, [year])

  // '' means follow the newest archived day rather than pin one. The request
  // then carries no date, the backend answers with whatever the plant has
  // most recently written, and the sheet rolls over at midnight on its own -
  // a screen left up in a control room does not need touching.
  const following = view === 'daily' && !date

  const { data: sheet, loading: busy, error, refreshing } = useFetch(
    () => (view === 'daily' ? fetchDailySheet(date || undefined)
      : view === 'monthly' ? fetchMonthlySheet(month, year)
        : fetchYearlySheet(year)),
    [view, date, month, year],
    {
      refetchInterval: view === 'daily' ? REFRESH.DAILY : REFRESH.PERIOD,
      // A month or a year cannot be read until its dropdowns have loaded.
      // Asking anyway is what sent `year=null` and left the sheet empty.
      enabled: view === 'daily' || (view === 'yearly' ? !!year : !!(month && year)),
    },
  )

  // Exporting FILES the workbook in the plant's reports folder; it does not
  // download. A download left the browser's own copy loose in Downloads beside
  // the filed one, which is the copy that got opened.
  //
  // A SUCCESSFUL export says nothing on the page - no banner naming the file
  // and its folder. The only sign is the button itself: "Saving…", then "Saved"
  // for a moment, then back to "Excel". The operator exports the same folder
  // every day and does not need to be told where it went each time.
  //
  // A FAILURE still speaks up. Staying silent there would be the one genuinely
  // bad outcome: the button would look identical whether the workbook was
  // filed or lost, and nothing downloads any more to give the game away.
  const [failed, setFailed] = React.useState('')
  const [saving, setSaving] = React.useState(false)
  const [justSaved, setJustSaved] = React.useState(false)
  const flashTimer = React.useRef(null)

  // The timer must not fire into an unmounted page, and a stale failure must
  // not outlive the period it belonged to.
  React.useEffect(() => () => clearTimeout(flashTimer.current), [])
  React.useEffect(() => { setFailed(''); setJustSaved(false) },
                  [view, date, month, year])

  const exportExcel = async () => {
    setSaving(true)
    setFailed('')
    setJustSaved(false)
    clearTimeout(flashTimer.current)
    try {
      view === 'daily' ? await saveDailySheetExcel(date || undefined)
        : view === 'monthly' ? await saveMonthlySheetExcel(month, year)
          : await saveYearlySheetExcel(year)
      setJustSaved(true)
      flashTimer.current = setTimeout(() => setJustSaved(false), 2000)
    } catch (err) {
      // The response interceptor rejects with a plain Error carrying the
      // backend's `detail`, so that lands in `err.message`.
      setFailed(err?.message || 'Export failed')
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <PageHeader
        title="Generation Reports"
      >
        <div className="flex gap-1">
          {VIEWS.map(v => (
            <button
              key={v.key}
              type="button"
              onClick={() => setView(v.key)}
              aria-pressed={view === v.key}
              className={`px-3 py-1 rounded-md border text-[11px] transition-colors ${
                view === v.key
                  ? 'bg-ge-accent/15 border-ge-accent text-ge-text1'
                  : 'bg-transparent border-ge-border2 text-ge-text3 hover:text-ge-text2'
              }`}
            >
              {v.label}
            </button>
          ))}
        </div>
      </PageHeader>

      <div className="card mb-3">
        <div className="card-title">Report Period</div>
        <FormRow>
          {view === 'daily' && (
            <FormGroup label="Report Date">
              <input type="date" className="form-control"
                value={date || sheet?.from_iso || ''}
                onChange={e => setDate(e.target.value)} />
            </FormGroup>
          )}
          {view !== 'daily' && (
            <FormGroup label="Year">
              <select className="form-control" value={year ?? ''}
                onChange={e => setYear(Number(e.target.value))}>
                {years.map(y => <option key={y} value={y}>{y}</option>)}
              </select>
            </FormGroup>
          )}
          {view === 'monthly' && (
            <FormGroup label="Month">
              <select className="form-control" value={month ?? ''}
                onChange={e => setMonth(Number(e.target.value))}>
                {months.map(m => <option key={m.month} value={m.month}>{m.name}</option>)}
              </select>
            </FormGroup>
          )}
          {view === 'daily' && !following && (
            <FormGroup label=" ">
              <button type="button" className="btn btn-outline"
                onClick={() => setDate('')}>
                Latest
              </button>
            </FormGroup>
          )}
          <FormGroup label="Export">
            <button type="button" className="btn btn-outline"
                    onClick={exportExcel} disabled={saving}>
              <MdFileDownload className="text-base" />
              {saving ? 'Saving…' : justSaved ? 'Saved' : 'Excel'}
            </button>
          </FormGroup>
        </FormRow>
      </div>

      {failed && (
        <div className="mb-4 rounded-lg border border-red-400/40 bg-red-500/10
                        px-4 py-2 text-sm text-red-300">
          Could not save the workbook: {failed}
        </div>
      )}

      <div className="card">
        <div className="flex items-center justify-between">
          <div className="card-title mb-0">Plant Parameter Sheet</div>
          <Freshness state={sheet?.freshness} refreshing={refreshing}
                     following={following} />
        </div>

        {(busy || error) && <Message busy={busy} error={error} />}

        {!busy && !error && sheet && (
          sheet.rows.length === 0
            ? <Message empty />
            : <SheetTable sheet={sheet} firstLabel={view === 'yearly' ? 'Month' : 'Date'} />
        )}
      </div>
    </>
  )
}

/* ── No charts on this page ─────────────────────────────── */
// DGR, MGR and YGR are the plant's parameter SHEETS, and the plant asked for
// the sheets alone. The bar chart and the energy-flow diagram that used to sit
// above the table are gone, here and from the workbooks.
//
// The components themselves still exist in components/Charts/ReportCharts.jsx,
// unimported, so putting them back is the import plus the one render line -
// nothing here has to be rebuilt. The dashboard's own charts are untouched;
// this was only ever about the three report sheets.

/* ── The table ───────────────────────────────────────────────────────────── */
// Seventy-two columns will not fit the window, so it scrolls sideways with the
// period column pinned — the same shape the workbook freezes to.

function SheetTable({ sheet, firstLabel }) {
  // The clock window the averaged readings were taken over, shown beside the
  // date. The yearly sheet's rows are months, so it carries none and the
  // column is left out rather than drawn empty.
  const showTime = (sheet.rows || []).some(r => r.time)

  // Two pinned columns, so the second has to start exactly where the first
  // ends. A hardcoded offset cannot: the date column is laid out by the table,
  // not by its min-width, and it comes out wider than any guess. Pinned at the
  // wrong offset the time column rides over the date while the table scrolls
  // sideways, which is the flicker at the seam. So measure the date header and
  // pin the time column to that, re-measuring whenever it changes.
  const dateRef = React.useRef(null)
  const [dateWidth, setDateWidth] = React.useState(0)

  React.useLayoutEffect(() => {
    const el = dateRef.current
    if (!el || !showTime) return undefined
    const measure = () => setDateWidth(el.getBoundingClientRect().width)
    measure()
    if (typeof ResizeObserver === 'undefined') return undefined
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [showTime, sheet])

  // A pixel of overlap rather than an exact join: at fractional scroll offsets
  // a seam between two pinned cells lets the scrolling content show through as
  // a flickering hairline. The date column sits above, so the overlap is
  // covered rather than seen.
  const timePin = dateWidth
    ? { left: `${Math.max(dateWidth - 1, 0)}px` }
    : { left: 0, visibility: 'hidden' }

  return (
    <div className="overflow-x-auto border border-ge-border2 rounded">
      <table className="text-[11px] border-collapse min-w-full">
        <thead>
          <tr className="bg-ge-elevated">
            <th ref={dateRef}
                className="sticky left-0 z-30 bg-ge-elevated text-left font-semibold
                           text-ge-text2 uppercase tracking-wider px-2.5 py-2
                           border-r border-ge-border whitespace-nowrap
                           min-w-[132px]">
              {firstLabel}
            </th>
            {showTime && (
              <th style={timePin}
                  className="sticky z-20 bg-ge-elevated text-left
                             font-semibold text-ge-text2 uppercase tracking-wider
                             px-2.5 py-2 border-r border-ge-border
                             whitespace-nowrap min-w-[110px]">
                Time
              </th>
            )}
            {sheet.columns.map(c => (
              <th key={c.name}
                  className="text-right font-semibold text-ge-text2 px-2.5 py-2
                             whitespace-nowrap border-l border-ge-border2/40">
                <div className="uppercase tracking-wider">{c.label}</div>
                {c.unit && (
                  <div className="normal-case tracking-normal text-ge-text3
                                  font-normal">({c.unit})</div>
                )}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sheet.rows.map((r, i) => (
            <tr key={r.label} className={i % 2 ? 'bg-ge-surface' : 'bg-ge-card'}>
              <td className={`sticky left-0 z-20 px-2.5 py-1.5 font-medium
                              text-ge-text1 border-r border-ge-border
                              whitespace-nowrap min-w-[132px]
                              ${i % 2 ? 'bg-ge-surface' : 'bg-ge-card'}`}>
                {r.label}
              </td>
              {showTime && (
                <td style={timePin}
                    className={`sticky z-10 px-2.5 py-1.5
                                text-ge-text2 border-r border-ge-border
                                whitespace-nowrap min-w-[110px] tabular-nums
                                ${i % 2 ? 'bg-ge-surface' : 'bg-ge-card'}`}>
                  {r.time || '—'}
                </td>
              )}
              {sheet.columns.map(c => (
                <td key={c.name}
                    className="text-right px-2.5 py-1.5 tabular-nums
                               whitespace-nowrap border-l border-ge-border2/40">
                  <Cell row={r} col={c} />
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** One cell: the tag's figure, or a dash where the tag wrote nothing. */
function Cell({ row, col }) {
  const v = col.text ? row.texts?.[col.name] : row.values?.[col.name]
  if (v === null || v === undefined) {
    return <span className="text-ge-text3">—</span>
  }
  if (col.text) return <span className="text-ge-text1">{v}</span>
  return (
    <span className="text-ge-text1">
      {v.toLocaleString(undefined, {
        minimumFractionDigits: col.dp, maximumFractionDigits: col.dp,
      })}
    </span>
  )
}

/* ── How old the plant's data is ─────────────────────────────────────────── */
// Not how old the request is. The page re-reads every minute and would look
// just as alive against a feed that stopped a fortnight ago, so what is shown
// here is the stamp on the newest row the historian wrote.

function Freshness({ state, refreshing, following }) {
  if (!state) return null
  const { live, as_of_display: stamp, age_seconds: age } = state

  if (!stamp) {
    return <span className="text-[11px] text-ge-text3">No data archived</span>
  }
  return (
    <span className="text-[11px] flex items-center gap-1.5">
      <span className={`inline-block w-1.5 h-1.5 rounded-full ${
        live ? 'bg-emerald-400' : 'bg-ge-text3'
      }`} />
      <span className={live ? 'text-ge-text3' : 'text-ge-text2'}>
        {live
          ? `Live${following ? '' : ' feed'} — plant data to ${stamp}`
          : `Feed stopped — last plant data ${stamp} (${since(age)} ago)`}
      </span>
      {refreshing && <Spinner className="w-3 h-3" />}
    </span>
  )
}

function since(seconds) {
  if (seconds === null || seconds === undefined) return 'some time'
  const m = Math.floor(seconds / 60)
  if (m < 60) return `${m} min`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h} h`
  return `${Math.floor(h / 24)} days`
}
