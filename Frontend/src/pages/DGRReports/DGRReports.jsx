// src/pages/DGRReports/DGRReports.jsx
//
// Daily Generation Report — layout phase.
//
// Every control below is live and holds its state; nothing is wired to the API
// yet, and no number on this page is invented. The sections that will carry
// plant data render a Pending marker instead of sample rows, because a
// plausible-looking figure on a monitoring screen is read as a real one.
//
// The data this page will use, when the endpoint exists: the DGR table, plus
// ICR1_OG_MFM for plant export. The DGR per-inverter columns carry spikes
// (2,340 MWh on 2026-11-30 against a metered 101.5), so the report will take
// generation from the meter and use DGR for the day's weather and plant
// start/stop — that decision is recorded in the backend README.

import React from 'react'
import { MdFileDownload, MdPictureAsPdf, MdTableChart } from 'react-icons/md'
import { PageHeader, FormRow, FormGroup, Pending } from '../../components/Common'
import { CAPACITY_MW } from '../../utils/site'

// The four inverters, by control room. Fixed plant topology, not data.
const INVERTERS = [
  { id: 'ICR1_INVERTER1', label: 'ICR1 · Inverter 1' },
  { id: 'ICR1_INVERTER2', label: 'ICR1 · Inverter 2' },
  { id: 'ICR2_INVERTER1', label: 'ICR2 · Inverter 1' },
  { id: 'ICR2_INVERTER2', label: 'ICR2 · Inverter 2' },
]

const INTERVALS = [
  { value: '15min', label: '15 Minutes' },
  { value: '30min', label: '30 Minutes' },
  { value: 'hourly', label: 'Hourly' },
]

// The summary tiles this report will carry. Values stay null until the endpoint
// exists — '--' is the honest reading, 0 would not be.
const SUMMARY = [
  { key: 'generation', label: 'Day Generation', unit: 'MWh' },
  { key: 'peak_power', label: 'Peak Power', unit: 'MW' },
  { key: 'insolation', label: 'Insolation', unit: 'kWh/m²' },
  { key: 'pr', label: 'Performance Ratio', unit: '%' },
  { key: 'specific_yield', label: 'Specific Yield', unit: 'kWh/kWp' },
  { key: 'plant_hours', label: 'Plant Running', unit: 'h' },
]

function SummaryTile({ label, unit }) {
  return (
    <div className="card !p-3">
      <div className="text-[10px] font-semibold text-ge-text3 uppercase tracking-widest">
        {label}
      </div>
      <div className="mt-1.5 flex items-baseline gap-1">
        <span className="text-xl font-semibold text-ge-text2">--</span>
        <span className="text-[11px] text-ge-text3">{unit}</span>
      </div>
    </div>
  )
}

export default function DGRReports() {
  const today = new Date().toISOString().slice(0, 10)
  const [date, setDate] = React.useState(today)
  const [interval, setIntervalValue] = React.useState('hourly')
  const [selected, setSelected] = React.useState(() => new Set(INVERTERS.map(i => i.id)))

  const toggle = (id) =>
    setSelected(prev => {
      const next = new Set(prev)
      next.has(id) ? next.delete(id) : next.add(id)
      return next
    })

  const allOn = selected.size === INVERTERS.length

  return (
    <>
      <PageHeader
        title="Daily Generation Report"
        subtitle={`One day of plant output — ${CAPACITY_MW} MW Meenakshi`}
      >
        <span className="status-pill pill-amber">Layout only</span>
      </PageHeader>

      {/* ── Filters ─────────────────────────────────────────────────────── */}
      <div className="card mb-3">
        <div className="card-title">Report Configuration</div>
        <FormRow>
          <FormGroup label="Report Date">
            <input
              type="date"
              className="form-control"
              value={date}
              max={today}
              onChange={e => setDate(e.target.value)}
            />
          </FormGroup>
          <FormGroup label="Interval">
            <select
              className="form-control"
              value={interval}
              onChange={e => setIntervalValue(e.target.value)}
            >
              {INTERVALS.map(i => (
                <option key={i.value} value={i.value}>{i.label}</option>
              ))}
            </select>
          </FormGroup>
          <FormGroup label="Source">
            <select className="form-control" defaultValue="plant">
              <option value="plant">Plant total (outgoing meter)</option>
              <option value="inverter">Per inverter</option>
            </select>
          </FormGroup>
        </FormRow>

        <div className="mt-3">
          <div className="flex items-center justify-between mb-1.5">
            <label className="form-label">Inverters</label>
            <button
              type="button"
              className="btn btn-outline btn-sm"
              onClick={() => setSelected(allOn ? new Set() : new Set(INVERTERS.map(i => i.id)))}
            >
              {allOn ? 'Clear all' : 'Select all'}
            </button>
          </div>
          <div className="flex flex-wrap gap-2">
            {INVERTERS.map(inv => {
              const on = selected.has(inv.id)
              return (
                <button
                  key={inv.id}
                  type="button"
                  onClick={() => toggle(inv.id)}
                  aria-pressed={on}
                  className={`px-2.5 py-1 rounded-md border text-[11px] transition-colors ${
                    on
                      ? 'bg-ge-accent/15 border-ge-accent text-ge-text1'
                      : 'bg-transparent border-ge-border2 text-ge-text3 hover:text-ge-text2'
                  }`}
                >
                  {inv.label}
                </button>
              )
            })}
          </div>
        </div>
      </div>

      {/* ── Summary ─────────────────────────────────────────────────────── */}
      <div className="card-title">Day Summary</div>
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2.5 mb-4">
        {SUMMARY.map(s => <SummaryTile key={s.key} label={s.label} unit={s.unit} />)}
      </div>

      {/* ── Generation table ────────────────────────────────────────────── */}
      <div className="card mb-3">
        <div className="card-title">Generation by Interval</div>
        <Pending
          icon="▦"
          height="h-64"
          label="Interval table"
          note={
            'Time, generation (kWh), peak power (MW) and cumulative export per bucket, ' +
            'from the outgoing meter. Needs the DGR endpoint.'
          }
        />
      </div>

      {/* ── Export ──────────────────────────────────────────────────────── */}
      <div className="card">
        <div className="card-title">Export</div>
        <div className="flex flex-wrap items-center gap-2">
          <button className="btn btn-outline" disabled>
            <MdTableChart className="text-base" /> Export CSV
          </button>
          <button className="btn btn-outline" disabled>
            <MdFileDownload className="text-base" /> Export Excel
          </button>
          <button className="btn btn-outline" disabled>
            <MdPictureAsPdf className="text-base" /> Export PDF
          </button>
          <span className="text-[11px] text-ge-text3">
            Enabled once the report returns rows.
          </span>
        </div>
      </div>
    </>
  )
}
