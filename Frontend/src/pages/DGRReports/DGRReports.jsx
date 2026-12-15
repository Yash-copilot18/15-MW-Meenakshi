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
// Note: `api` unwraps responses (api.js:18 - `res => res.data`), so every call
// below resolves to the report body itself, not to an axios response.
import {
  fetchGenerationYears, fetchGenerationMonths,
  fetchDailySheet, fetchMonthlySheet, fetchYearlySheet,
  dailySheetExcelUrl, monthlySheetExcelUrl, yearlySheetExcelUrl,
} from '../../services/api'

const VIEWS = [
  { key: 'daily',   label: 'Daily' },
  { key: 'monthly', label: 'Monthly' },
  { key: 'yearly',  label: 'Yearly' },
]

function Message({ busy, error, empty }) {
  if (busy) return <div className="flex items-center gap-2 py-8 justify-center text-ge-text3"><Spinner /> Reading the archive…</div>
  if (error) return <div className="py-8 text-center text-red-400 text-[12px]">{error}</div>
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

  const [sheet, setSheet] = React.useState(null)
  const [busy, setBusy] = React.useState(false)
  const [error, setError] = React.useState(null)
  const req = React.useRef(0)

  // The years and months the archive actually holds drive the pickers, so a
  // period that was never recorded cannot be chosen and read as an empty plant.
  React.useEffect(() => {
    fetchGenerationYears()
      .then(body => {
        const ys = body?.years || []
        setYears(ys)
        if (ys.length && year === null) setYear(ys[ys.length - 1])
      })
      .catch(() => setYears([]))
  }, [])                                              // eslint-disable-line

  React.useEffect(() => {
    if (!year) return
    fetchGenerationMonths(year)
      .then(body => {
        const ms = body?.months || []
        setMonths(ms)
        if (ms.length) setMonth(m => (ms.some(x => x.month === m) ? m : ms[ms.length - 1].month))
      })
      .catch(() => setMonths([]))
  }, [year])

  React.useEffect(() => {
    const id = ++req.current
    const call = view === 'daily' ? fetchDailySheet(date || undefined)
      : view === 'monthly' ? (month && year ? fetchMonthlySheet(month, year) : null)
        : (year ? fetchYearlySheet(year) : null)
    if (!call) return
    // Drop the previous period's payload before fetching: the three views carry
    // different row shapes, and rendering the old one against the new view puts
    // undefined through the table while the request is in flight.
    setBusy(true); setError(null); setSheet(null)
    call
      .then(body => { if (id === req.current) { setSheet(body); setBusy(false) } })
      .catch(e => {
        if (id !== req.current) return
        // The interceptor has already turned the backend's detail into the
        // Error's message, so there is no response object left to dig into.
        setError(e?.message || 'The sheet could not be read.')
        setSheet(null); setBusy(false)
      })
  }, [view, date, month, year])

  // On the first daily load the backend picks the newest archived day; adopt it
  // so the date box shows what is actually on screen.
  React.useEffect(() => {
    if (view === 'daily' && !date && sheet?.from_iso) setDate(sheet.from_iso)
  }, [view, sheet, date])

  const excelUrl = view === 'daily' ? dailySheetExcelUrl(date || undefined)
    : view === 'monthly' ? monthlySheetExcelUrl(month, year)
      : yearlySheetExcelUrl(year)

  return (
    <>
      <PageHeader
        title="Generation Reports"
        subtitle="Plant parameter sheet — daily, monthly and yearly"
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
              <input type="date" className="form-control" value={date}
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
          <FormGroup label="Export">
            <a className="btn btn-outline" href={excelUrl}>
              <MdFileDownload className="text-base" /> Excel
            </a>
          </FormGroup>
        </FormRow>
      </div>

      <div className="card">
        <div className="card-title">
          Plant Parameter Sheet
          <span className="ml-2 normal-case tracking-normal text-[11px] text-ge-text3">
            every archived tag — scroll sideways
          </span>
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

/* ── The table ───────────────────────────────────────────────────────────── */
// Seventy-two columns will not fit the window, so it scrolls sideways with the
// period column pinned — the same shape the workbook freezes to.

function SheetTable({ sheet, firstLabel }) {
  return (
    <div className="overflow-x-auto border border-ge-border2 rounded">
      <table className="text-[11px] border-collapse min-w-full">
        <thead>
          <tr className="bg-ge-elevated">
            <th className="sticky left-0 z-20 bg-ge-elevated text-left font-semibold
                           text-ge-text2 uppercase tracking-wider px-2.5 py-2
                           border-r border-ge-border whitespace-nowrap
                           min-w-[132px]">
              {firstLabel}
            </th>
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
              <td className={`sticky left-0 z-10 px-2.5 py-1.5 font-medium
                              text-ge-text1 border-r border-ge-border
                              whitespace-nowrap min-w-[132px]
                              ${i % 2 ? 'bg-ge-surface' : 'bg-ge-card'}`}>
                {r.label}
              </td>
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
