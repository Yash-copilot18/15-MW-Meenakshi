// src/pages/Preconfigured/Preconfigured.jsx
//
// Preconfigured reports — layout phase.
//
// A template is a saved choice of equipment, tags, interval and aggregation.
// The templates listed here describe reports this plant can actually produce
// from its own tables — they are not invented examples, and each one names the
// source it will read. Generating is disabled until the endpoint exists.

import React from 'react'
import { MdPlayArrow, MdVisibility } from 'react-icons/md'
import { PageHeader, FormRow, FormGroup, SearchInput, Pending } from '../../components/Common'

// The categories are the four equipment types the plant reports on, so a
// template's category says which tables it reads rather than describing it in
// the abstract. Nothing here is selectable that the Equipment Type dropdown
// does not also offer.
const CATEGORIES = ['All', 'Inverter', 'SMB', 'MFM', 'IDT']

// Each template maps onto real tables in ACE15MW.
const TEMPLATES = [
  {
    id: 'daily-generation',
    name: 'Daily Generation Summary',
    category: 'MFM',
    detail: 'Plant export per interval with peak power and cumulative total.',
    source: 'ICR1_OG_MFM',
  },
  {
    id: 'monthly-generation',
    name: 'Monthly Generation',
    category: 'MFM',
    detail: 'Export totalled by calendar month, from the outgoing meter.',
    source: 'ICR1_OG_MFM',
  },
  {
    id: 'inverter-performance',
    name: 'Inverter Performance',
    category: 'Inverter',
    detail: 'AC and DC power, voltage, current and generation for all four inverters.',
    source: 'ICR1/ICR2_INVERTER1/2',
  },
  {
    id: 'inverter-thermal',
    name: 'Inverter Thermal',
    category: 'Inverter',
    detail: 'Cabinet and the four IGBT temperatures, with ambient alongside.',
    source: 'ICR1/ICR2_INVERTER1/2',
  },
  {
    id: 'string-currents',
    name: 'String Combiner Currents',
    category: 'SMB',
    detail: 'Per-string current and DC power across all sixty monitoring boxes.',
    source: '60 × *_SMB*',
  },
  {
    id: 'smb-generation',
    name: 'SMB Generation',
    category: 'SMB',
    detail: 'DC generation per box, as the rise in its counter over the period.',
    source: '60 × *_SMB*',
  },
  {
    id: 'energy-meters',
    name: 'Energy Meter Readings',
    category: 'MFM',
    detail: 'Import and export energy, power, power factor and frequency per meter.',
    source: '7 × *_MFM',
  },
  {
    id: 'transformer',
    name: 'Transformer Temperatures',
    category: 'IDT',
    detail: 'Oil and winding temperature indicators for both inverter duty transformers.',
    source: 'ICR1_IDT, ICR2_IDT',
  },
]

function TemplateCard({ tpl, selected, onSelect }) {
  return (
    <button
      type="button"
      onClick={() => onSelect(tpl.id)}
      aria-pressed={selected}
      className={`card !p-3 text-left transition-colors ${
        selected ? 'border-ge-accent bg-ge-accent/5' : 'hover:border-ge-border2'
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="text-[13px] font-medium text-ge-text1">{tpl.name}</span>
        <span className="status-pill pill-blue flex-shrink-0">{tpl.category}</span>
      </div>
      <p className="mt-1 text-[11px] text-ge-text3 leading-snug">{tpl.detail}</p>
      <p className="mt-1.5 text-[10px] text-ge-text3 font-mono truncate">{tpl.source}</p>
    </button>
  )
}

export default function Preconfigured() {
  const today = new Date().toISOString().slice(0, 10)
  const weekAgo = new Date(Date.now() - 6 * 86400000).toISOString().slice(0, 10)

  const [category, setCategory] = React.useState('All')
  const [search, setSearch] = React.useState('')
  const [selected, setSelected] = React.useState(null)
  const [from, setFrom] = React.useState(weekAgo)
  const [to, setTo] = React.useState(today)

  const visible = TEMPLATES.filter(t => {
    if (category !== 'All' && t.category !== category) return false
    if (!search.trim()) return true
    const q = search.toLowerCase()
    return t.name.toLowerCase().includes(q) || t.detail.toLowerCase().includes(q)
  })

  const chosen = TEMPLATES.find(t => t.id === selected)

  return (
    <>
      <PageHeader
        title="Preconfigured Reports"
        subtitle="Saved report definitions — pick one, set a range, generate"
      >
        <span className="status-pill pill-amber">Layout only</span>
      </PageHeader>

      {/* ── Filter ──────────────────────────────────────────────────────── */}
      <div className="card mb-3">
        <div className="card-title">Templates</div>
        <div className="flex flex-wrap items-center gap-2 mb-3">
          <div className="inline-flex rounded-md border border-ge-border overflow-hidden">
            {CATEGORIES.map(c => (
              <button
                key={c}
                type="button"
                onClick={() => setCategory(c)}
                aria-pressed={category === c}
                className={`px-3 py-1.5 text-[11px] font-medium transition-colors border-r
                            border-ge-border last:border-r-0 ${
                  category === c
                    ? 'bg-ge-accent/15 text-ge-text1'
                    : 'bg-transparent text-ge-text3 hover:text-ge-text2 hover:bg-ge-elevated'
                }`}
              >
                {c}
              </button>
            ))}
          </div>
          <div className="flex-1 min-w-[180px]">
            <SearchInput value={search} onChange={setSearch} placeholder="Search templates…" />
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-2.5">
          {visible.map(t => (
            <TemplateCard key={t.id} tpl={t} selected={selected === t.id} onSelect={setSelected} />
          ))}
        </div>
        {visible.length === 0 && (
          <div className="text-[12px] text-ge-text3 py-6 text-center">
            No template matches that search.
          </div>
        )}
      </div>

      {/* ── Range and actions ───────────────────────────────────────────── */}
      <div className="card mb-3">
        <div className="card-title">Range</div>
        <FormRow>
          <FormGroup label="From">
            <input type="date" className="form-control" value={from} max={to}
                   onChange={e => setFrom(e.target.value)} />
          </FormGroup>
          <FormGroup label="To">
            <input type="date" className="form-control" value={to} min={from} max={today}
                   onChange={e => setTo(e.target.value)} />
          </FormGroup>
          <FormGroup label="Interval">
            <select className="form-control" defaultValue="hourly">
              <option value="1min">1 Minute (instant)</option>
              <option value="15min">15 Minutes</option>
              <option value="30min">30 Minutes</option>
              <option value="hourly">Hourly</option>
              <option value="daily">Daily</option>
            </select>
          </FormGroup>
        </FormRow>

        <div className="flex flex-wrap items-center gap-2 mt-3">
          <button className="btn btn-success" disabled>
            <MdPlayArrow className="text-base" /> Generate
          </button>
          <button className="btn btn-outline" disabled>
            <MdVisibility className="text-base" /> Preview
          </button>
          <span className="text-[11px] text-ge-text3">
            {chosen
              ? `Selected: ${chosen.name}. Enabled once the template endpoint exists.`
              : 'Select a template above.'}
          </span>
        </div>
      </div>

      {/* ── Preview ─────────────────────────────────────────────────────── */}
      <div className="card">
        <div className="card-title">Preview</div>
        <Pending
          icon="▦"
          height="h-56"
          label="Report preview"
          note="The first rows the chosen template returns, before exporting the full range."
        />
      </div>
    </>
  )
}
