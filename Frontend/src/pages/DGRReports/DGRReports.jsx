// src/pages/DGRReports/DGRReports.jsx
//
// Generation reports — Daily, Monthly and Yearly, per inverter.
//
// Every figure comes from /api/v1/generation, which counts the archive in one
// place so the three views reconcile: a month is the sum of its days, a year
// the sum of its months.
//
// Nothing here is invented, and nothing questionable is printed as though it
// were solid. The archive carries two faults - a TODAY tag that sometimes
// mirrors the lifetime counter, and gaps of up to 64 hours - so a figure the
// backend cannot vouch for arrives flagged, and this page shows the flag next
// to the number with the reason behind it. A day nobody recorded shows a dash,
// never a zero: a plant that generated nothing and a plant nobody was watching
// look identical in a total, and only one of them is a problem.

import React from 'react'
import { MdFileDownload, MdWarningAmber, MdCheckCircleOutline } from 'react-icons/md'
import { PageHeader, FormRow, FormGroup, DataTable, Spinner } from '../../components/Common'
// Note: `api` unwraps responses (api.js:18 - `res => res.data`), so every call
// below resolves to the report body itself, not to an axios response.
import {
  fetchDailyGeneration, fetchMonthlyGeneration, fetchYearlyGeneration,
  fetchGenerationYears, fetchGenerationMonths,
  dailyGenerationExcelUrl, monthlyGenerationExcelUrl, yearlyGenerationExcelUrl,
  fetchDailySheet, fetchMonthlySheet, fetchYearlySheet,
  dailySheetExcelUrl, monthlySheetExcelUrl, yearlySheetExcelUrl,
} from '../../services/api'

const VIEWS = [
  { key: 'daily',   label: 'Daily' },
  { key: 'monthly', label: 'Monthly' },
  { key: 'yearly',  label: 'Yearly' },
]

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December']

const num = (v, dp = 3) =>
  v === null || v === undefined ? '—'
    : v.toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp })

/** A figure, with its flag if it carries one. */
function Figure({ mwh, suspect, reason }) {
  if (mwh === null || mwh === undefined) {
    return <span className="text-ge-text3" title="Nothing archived for this period">—</span>
  }
  if (!suspect) return <span>{num(mwh)}</span>
  return (
    <span className="inline-flex items-center gap-1 text-amber-400" title={reason}>
      {num(mwh)}
      <MdWarningAmber className="text-[13px] shrink-0" aria-label="marked" />
    </span>
  )
}

function QualityPill({ quality, reason }) {
  if (quality === 'ok') {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] text-emerald-400">
        <MdCheckCircleOutline className="text-[13px]" /> Complete
      </span>
    )
  }
  const word = quality === 'no_data' ? 'Not archived'
    : quality === 'partial' ? 'Incomplete'
      : quality === 'check' ? 'Check meter'
        : 'Marked'
  return (
    <span className="inline-flex items-center gap-1 text-[11px] text-amber-400" title={reason}>
      <MdWarningAmber className="text-[13px]" /> {word}
    </span>
  )
}

function Tile({ label, value, unit, tone = '' }) {
  return (
    <div className="card !p-3">
      <div className="text-[10px] font-semibold text-ge-text3 uppercase tracking-widest">
        {label}
      </div>
      <div className="mt-1.5 flex items-baseline gap-1">
        <span className={`text-xl font-semibold ${tone || 'text-ge-text2'}`}>{value}</span>
        {unit && <span className="text-[11px] text-ge-text3">{unit}</span>}
      </div>
    </div>
  )
}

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

  const [data, setData] = React.useState(null)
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
    const call = view === 'daily' ? fetchDailyGeneration(date || undefined)
      : view === 'monthly' ? (month && year ? fetchMonthlyGeneration(month, year) : null)
        : (year ? fetchYearlyGeneration(year) : null)
    if (!call) return
    // Drop the previous view's payload before fetching. The three views carry
    // different shapes, and rendering the old one against the new view puts
    // undefined through the table while the request is in flight.
    setBusy(true); setError(null); setData(null)
    call
      .then(body => { if (id === req.current) { setData(body); setBusy(false) } })
      .catch(e => {
        if (id !== req.current) return
        // The interceptor has already turned the backend's detail into the
        // Error's message, so there is no response object left to dig into.
        setError(e?.message || 'The report could not be read.')
        setData(null); setBusy(false)
      })
  }, [view, date, month, year])

  // On the first daily load the backend picks the newest archived day; adopt it
  // so the date box shows what is actually on screen.
  React.useEffect(() => {
    if (view === 'daily' && !date && data?.date) setDate(data.date)
  }, [view, data, date])

  const excelUrl = view === 'daily' ? dailyGenerationExcelUrl(date || undefined)
    : view === 'monthly' ? monthlyGenerationExcelUrl(month, year)
      : yearlyGenerationExcelUrl(year)

  return (
    <>
      <PageHeader
        title="Generation Reports"
        subtitle="Per-inverter generation — daily, monthly and yearly"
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

      {(busy || error) && <div className="card mb-3"><Message busy={busy} error={error} /></div>}

      {!busy && !error && data && view === 'daily'   && <Daily   data={data} />}
      {!busy && !error && data && view === 'monthly' && <Monthly data={data} />}
      {!busy && !error && data && view === 'yearly'  && <Yearly  data={data} />}

      {!busy && !error && data && (
        <ParameterSheet view={view} date={date} month={month} year={year} />
      )}
    </>
  )
}

/* ── The DGR parameter sheet ─────────────────────────────────────────────── */
// Every archived tag across the page, which is how the plant reads a DGR: one
// row for a day, a row for each archived day of a month, twelve for a year.
// Seventy-two columns will not fit the window, so the table scrolls sideways
// with the period column pinned - the same shape the workbook freezes to.

function ParameterSheet({ view, date, month, year }) {
  const [sheet, setSheet] = React.useState(null)
  const [busy, setBusy] = React.useState(false)
  const [error, setError] = React.useState(null)

  React.useEffect(() => {
    const call = view === 'daily' ? fetchDailySheet(date || undefined)
      : view === 'monthly' ? (month && year ? fetchMonthlySheet(month, year) : null)
        : (year ? fetchYearlySheet(year) : null)
    if (!call) return

    let live = true
    setBusy(true); setError(null); setSheet(null)
    call
      .then(body => { if (live) setSheet(body) })
      .catch(e => { if (live) setError(e?.message || 'Could not load the sheet.') })
      .finally(() => { if (live) setBusy(false) })
    return () => { live = false }
  }, [view, date, month, year])

  const excel = view === 'daily' ? dailySheetExcelUrl(date || undefined)
    : view === 'monthly' ? monthlySheetExcelUrl(month, year)
      : yearlySheetExcelUrl(year)

  return (
    <div className="card mt-3">
      <div className="flex items-center justify-between mb-2">
        <div className="card-title mb-0">
          Plant Parameter Sheet
          <span className="ml-2 normal-case tracking-normal text-[11px] text-ge-text3">
            every archived tag — scroll sideways
          </span>
        </div>
        <a href={excel} className="btn-secondary text-[11px] py-1 px-2.5 flex items-center gap-1.5">
          <MdFileDownload className="text-sm" /> Excel
        </a>
      </div>

      {(busy || error) && <Message busy={busy} error={error} />}

      {!busy && !error && sheet && (
        <>
          <div className="overflow-x-auto border border-ge-border2 rounded">
            <table className="text-[11px] border-collapse min-w-full">
              <thead>
                <tr className="bg-ge-elevated">
                  <th className="sticky left-0 z-20 bg-ge-elevated text-left font-semibold
                                 text-ge-text2 uppercase tracking-wider px-2.5 py-2
                                 border-r border-ge-border whitespace-nowrap
                                 min-w-[132px]">
                    {view === 'yearly' ? 'Month' : 'Date'}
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
                      {r.quality !== 'ok' && (
                        <MdWarningAmber className="inline ml-1 text-[12px] text-amber-400"
                                        title={r.note} />
                      )}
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
          <div className="text-[11px] text-ge-text3 pt-2">
            {sheet.archived} period(s) archived. A dash is a tag that wrote
            nothing for that period — not a reading of zero.
          </div>
        </>
      )}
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

/* ── Daily ──────────────────────────────────────────────────────────────── */

function Daily({ data }) {
  const rows = (data.inverters || []).map((inv, i) => ({ ...inv, sno: i + 1 }))
  const ratio = data.meter_ratio
  const short = data.quality !== 'ok'

  return (
    <>
      <div className="card-title">Day Summary</div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5 mb-4">
        <Tile label="Day Generation" value={num(data.total_mwh)} unit="MWh" />
        <Tile label="Metered Export" value={num(data.meter_mwh)} unit="MWh" />
        <Tile
          label="Inverter / Meter"
          value={ratio ? ratio.toFixed(3) : '—'}
          tone={ratio ? (data.meter_agrees ? 'text-emerald-400' : 'text-amber-400') : ''}
        />
        <Tile label="Insolation" value={num(data.insolation, 2)} unit="kWh/m²" />
      </div>

      <div className="card mb-3">
        <div className="card-title">
          Inverter Daily Generation — {data.date_display || data.date}
        </div>
        <DataTable
          fixed
          columns={[
            { key: 'sno', label: 'S.NO', align: 'center', width: '12%' },
            { key: 'label', label: 'INVERTER', align: 'center', width: '44%' },
            {
              key: 'mwh', label: 'DAILY GENERATION (MWh)', align: 'right', width: '44%',
              render: (_v, r) => <Figure mwh={r.mwh} suspect={r.suspect} reason={r.reason} />,
            },
          ]}
          rows={rows}
          emptyMsg="Nothing archived for this day."
        />
        <div className="flex items-center justify-between px-1 pt-2 border-t border-ge-border2 mt-1">
          <span className="text-[11px] font-semibold text-ge-text2 uppercase tracking-wider">
            Total
          </span>
          <span className="text-[13px] font-semibold text-ge-text1">
            {num(data.total_mwh)} MWh
          </span>
        </div>
        {short && (
          <div className="text-[11px] text-amber-400 pt-2 flex items-start gap-1.5">
            <MdWarningAmber className="text-[13px] mt-[1px] shrink-0" />
            <span>{dayNote(data)}</span>
          </div>
        )}
      </div>

      <MeterNote data={data} />
    </>
  )
}

/** One line on why a day is not whole — shown only when it is not. */
function dayNote(data) {
  const worst = (data.inverters || []).find(i => i.reason)
  if (data.quality === 'check') {
    return 'The plant export meter does not agree with this figure by more than '
      + 'transformer loss explains. The day is worth a second look.'
  }
  return worst?.reason
    ? `This day is incomplete — ${worst.reason}.`
    : 'This day is incomplete.'
}

function MeterNote({ data }) {
  if (data.meter_mwh === null || data.meter_mwh === undefined) {
    return (
      <div className="card">
        <div className="text-[11px] text-ge-text3">
          The plant export meter reported no usable figure for this day, so the
          inverter total has no independent cross-check here.
        </div>
      </div>
    )
  }
  return (
    <div className="card">
      <div className="text-[11px] text-ge-text3">
        Cross-check: the inverters total <strong className="text-ge-text2">{num(data.total_mwh)} MWh</strong>
        {' '}against <strong className="text-ge-text2">{num(data.meter_mwh)} MWh</strong> at the plant
        export meter — a ratio of {data.meter_ratio?.toFixed(3) ?? '—'}.
        {data.meter_agrees
          ? ' That gap is the expected transformer and line loss.'
          : ' That is wider than transformer loss explains; treat the day with care.'}
      </div>
    </div>
  )
}

/* ── Monthly and Yearly share one matrix ────────────────────────────────── */

function Matrix({ title, firstLabel, rows, invs, totals, footer }) {
  return (
    <div className="card mb-3">
      <div className="card-title">{title}</div>
      <DataTable
        columns={[
          { key: 'label', label: firstLabel, align: 'left' },
          ...invs.map((i, n) => ({
            key: i.id || `inv${n}`, label: `${i.label} (MWh)`, align: 'right',
            render: (_v, r) => {
              const cell = r.cells[i.id] || {}
              return <Figure mwh={cell.mwh} suspect={cell.suspect} reason={cell.reason} />
            },
          })),
          {
            key: 'total', label: 'TOTAL (MWh)', align: 'right',
            render: v => <strong>{num(v)}</strong>,
          },
          {
            key: 'quality', label: '', align: 'left',
            render: (_v, r) => (r.quality === 'ok'
              ? <span className="text-ge-text3">—</span>
              : <QualityPill quality={r.quality} reason={r.note} />),
          },
        ]}
        rows={rows}
        emptyMsg="Nothing archived for this period."
      />
      <div className="flex items-center justify-between px-1 pt-2 border-t border-ge-border2 mt-1">
        <span className="text-[11px] font-semibold text-ge-text2 uppercase tracking-wider">
          Total
        </span>
        <span className="text-[13px] font-semibold text-ge-text1">
          {num(totals.total_mwh)} MWh
        </span>
      </div>
      {footer && <div className="text-[11px] text-ge-text3 pt-2">{footer}</div>}
    </div>
  )
}

function Monthly({ data }) {
  const invs = data.inverters || []
  // Only days the archive reached. A month part-way through was printing a row
  // of dashes for every day still to come, which buries the days that have data.
  const rows = (data.days || []).filter(d => d.total_mwh !== null).map(d => ({
    label: d.date_display || d.date,
    cells: Object.fromEntries((d.inverters || []).map(i => [i.inverter, i])),
    total: d.total_mwh,
    quality: d.quality,
    note: (d.inverters || []).find(i => i.suspect)?.reason || '',
  }))
  const t = data.totals || {}
  return (
    <>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5 mb-4">
        <Tile label="Month Generation" value={num(t.total_mwh)} unit="MWh" />
        <Tile label="Days Archived" value={`${t.days_with_data ?? 0} / ${t.days_in_range ?? 0}`} />
        <Tile label="Days Marked" value={t.days_suspect ?? 0}
          tone={t.days_suspect ? 'text-amber-400' : 'text-emerald-400'} />
        <Tile label="Daily Average"
          value={t.days_with_data ? num(t.total_mwh / t.days_with_data) : '—'} unit="MWh" />
      </div>
      <Matrix
        title={`Inverter Monthly Generation — ${data.month_name} ${data.year}`}
        firstLabel="DATE" rows={rows} invs={invs} totals={t}
        footer={`${t.days_with_data ?? 0} day(s) archived of ${t.days_in_range ?? 0}, ${t.days_suspect ?? 0} marked.`}
      />
    </>
  )
}

// A month is only doubtful when enough of it is missing to move the total.
// November 2026 is 4 short days out of 30 and lands within a percent of the
// meter; marking it would say "do not trust 2,370 MWh", which is not true.
const INCOMPLETE_SHARE = 0.25
const monthDoubtful = m =>
  !m.days_with_data || (m.days_suspect || 0) / m.days_with_data > INCOMPLETE_SHARE
const monthNote = m => {
  if (!m.days_suspect) return ''
  const s = `${m.days_suspect} of ${m.days_with_data} archived day(s) incomplete`
  return monthDoubtful(m) ? s : `${s}; total still sound`
}

function Yearly({ data }) {
  const invs = data.inverters || []
  const rows = (data.months || []).map(m => ({
    label: `${m.month_name} ${data.year}`,
    cells: Object.fromEntries(invs.map(i => [i.id, {
      mwh: m.inverters?.[i.id],
      suspect: monthDoubtful(m),
      reason: monthNote(m),
    }])),
    total: m.total_mwh,
    quality: monthDoubtful(m) ? m.quality : 'ok',
    note: monthNote(m),
  }))
  const t = data.totals || {}
  return (
    <>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5 mb-4">
        <Tile label="Year Generation" value={num(t.total_mwh)} unit="MWh" />
        <Tile label="Months With Data" value={(data.months || []).length} />
        <Tile label="Days Archived" value={`${t.days_with_data ?? 0} / ${t.days_in_range ?? 0}`} />
        <Tile label="Days Marked" value={t.days_suspect ?? 0}
          tone={t.days_suspect ? 'text-amber-400' : 'text-emerald-400'} />
      </div>
      <Matrix
        title={`Inverter Yearly Generation — ${data.year}`}
        firstLabel="MONTH" rows={rows} invs={invs} totals={t}
        footer={`${t.days_with_data ?? 0} day(s) archived of ${t.days_in_range ?? 0} in the year, ${t.days_suspect ?? 0} marked.`}
      />
    </>
  )
}
