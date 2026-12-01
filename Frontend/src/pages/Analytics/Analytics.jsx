// src/pages/Analytics/Analytics.jsx
//
// Plant analytics — layout phase.
//
// The period selector and date range are live. The KPI tiles and chart areas
// are marked pending rather than filled with sample series: a chart with a
// plausible curve on it is indistinguishable from a real one at a glance, and
// this plant's operators will read these screens as fact.
//
// When the endpoints exist these will come from DASHBORAD_TREND (power, GHI,
// GTI at one-minute cadence), WMS (module and ambient temperature, wind,
// humidity) and ICR1_OG_MFM (export energy).

import React from 'react'
import { PageHeader, FormRow, FormGroup, Pending } from '../../components/Common'

const PERIODS = [
  { value: 'day', label: 'Day' },
  { value: 'week', label: 'Week' },
  { value: 'month', label: 'Month' },
]

const KPIS = [
  { key: 'energy', label: 'Energy Exported', unit: 'MWh' },
  { key: 'peak', label: 'Peak Power', unit: 'MW' },
  { key: 'pr', label: 'Performance Ratio', unit: '%' },
  { key: 'insolation', label: 'Insolation', unit: 'kWh/m²' },
  { key: 'availability', label: 'Grid Availability', unit: '%' },
  { key: 'yield', label: 'Specific Yield', unit: 'kWh/kWp' },
]

const CHARTS = [
  {
    key: 'power_irradiance',
    title: 'Power and Irradiance',
    note: 'Plant power against GHI over the period, from DASHBORAD_TREND.',
  },
  {
    key: 'energy_trend',
    title: 'Energy by Day',
    note: 'Daily export from the outgoing meter across the selected range.',
  },
  {
    key: 'inverter_compare',
    title: 'Inverter Comparison',
    note: 'The four inverters side by side — generation and peak AC power.',
  },
  {
    key: 'pr_trend',
    title: 'Performance Ratio Trend',
    note: 'PR per day. Needs the DC nameplate set before it reads correctly.',
  },
  {
    key: 'temperature',
    title: 'Module and Ambient Temperature',
    note: 'From WMS, with the inverter cabinet readings overlaid.',
  },
  {
    key: 'losses',
    title: 'Loss Breakdown',
    note: 'Inverter output against metered export — the transformer and line loss.',
  },
]

function KpiTile({ label, unit }) {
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

export default function Analytics() {
  const today = new Date().toISOString().slice(0, 10)
  const monthAgo = new Date(Date.now() - 29 * 86400000).toISOString().slice(0, 10)

  const [period, setPeriod] = React.useState('day')
  const [from, setFrom] = React.useState(monthAgo)
  const [to, setTo] = React.useState(today)

  return (
    <>
      <PageHeader
        title="Analytics"
        subtitle="Generation, irradiance and performance over a period"
      >
        <span className="status-pill pill-amber">Layout only</span>
      </PageHeader>

      {/* ── Period and range ────────────────────────────────────────────── */}
      <div className="card mb-3">
        <div className="card-title">Period</div>

        {/* Segmented control — the same shape the Dashboard's chart toggle uses. */}
        <div className="inline-flex rounded-md border border-ge-border overflow-hidden mb-3">
          {PERIODS.map(p => (
            <button
              key={p.value}
              type="button"
              onClick={() => setPeriod(p.value)}
              aria-pressed={period === p.value}
              className={`px-3.5 py-1.5 text-[11px] font-medium transition-colors border-r
                          border-ge-border last:border-r-0 ${
                period === p.value
                  ? 'bg-ge-accent/15 text-ge-text1'
                  : 'bg-transparent text-ge-text3 hover:text-ge-text2 hover:bg-ge-elevated'
              }`}
            >
              {p.label}
            </button>
          ))}
        </div>

        <FormRow>
          <FormGroup label="From">
            <input type="date" className="form-control" value={from} max={to}
                   onChange={e => setFrom(e.target.value)} />
          </FormGroup>
          <FormGroup label="To">
            <input type="date" className="form-control" value={to} min={from} max={today}
                   onChange={e => setTo(e.target.value)} />
          </FormGroup>
          <FormGroup label="Equipment">
            <select className="form-control" defaultValue="plant">
              <option value="plant">Whole plant</option>
              <option value="icr1">ICR1</option>
              <option value="icr2">ICR2</option>
            </select>
          </FormGroup>
        </FormRow>
      </div>

      {/* ── KPIs ────────────────────────────────────────────────────────── */}
      <div className="card-title">Key Figures</div>
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2.5 mb-4">
        {KPIS.map(k => <KpiTile key={k.key} label={k.label} unit={k.unit} />)}
      </div>

      {/* ── Charts ──────────────────────────────────────────────────────── */}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">
        {CHARTS.map(c => (
          <div key={c.key} className="card !p-3">
            <div className="card-title !mb-2">{c.title}</div>
            <Pending icon="◠" height="h-48" label={c.title} note={c.note} />
          </div>
        ))}
      </div>

      {/* ── Table ───────────────────────────────────────────────────────── */}
      <div className="card">
        <div className="card-title">Period Detail</div>
        <Pending
          icon="▦"
          height="h-56"
          label="Per-day breakdown"
          note="Date, export, peak power, insolation, PR and specific yield for every day in range."
        />
      </div>
    </>
  )
}
