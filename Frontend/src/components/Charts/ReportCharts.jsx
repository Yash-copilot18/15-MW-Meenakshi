// src/components/Charts/ReportCharts.jsx
//
// The charts above the DGR / MGR / YGR parameter sheet.
//
// All three read the sheet the table already has - the same `columns` and
// `rows` the backend sent - so a chart and the table under it cannot disagree
// about a figure. Nothing is re-fetched and nothing is recomputed from a
// second source.
//
// What each period gets, and why:
//
//   · A MONTH and a YEAR are a series. The question is how the days (or the
//     months) compare, so they get a column chart - one bar a row, in the
//     sheet's own order.
//
//   · A DAY is a single row, so a series chart of it would be one bar. The two
//     questions worth asking about one day are which machine contributed what,
//     and where the energy went - so the day gets a per-inverter column chart
//     and an energy-flow diagram.
//
// Missing data is never drawn as zero. A row where no inverter reported is
// left out of the chart entirely; a row where only some reported is drawn in
// the warning colour and says so on hover. A plant that generated nothing and
// a plant nobody was watching look identical in a zero bar, and only one of
// them is a problem.

import React from 'react'
import {
  ResponsiveContainer, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip,
  LabelList, Cell, Sankey, Layer, Rectangle,
} from 'recharts'
import { useChartColors } from '../../utils/chartColors'
import { columnValueLabel, domainMax, CHART_LABEL_COLOR } from '../../utils/chartValueLabel'

const TICK = { fill: CHART_LABEL_COLOR, fontSize: 10 }

// A bar's thickness is capped rather than set: a month's thirty columns still
// shrink to fit, while a four-inverter day stops spreading each bar across a
// quarter of the card. Same cap as the dashboard's charts, so the two pages
// look like one product. See the note in Charts/index.jsx.
const MAX_BAR_PX = 48

// Axis titles. Without them a reader has to infer from the tick values what
// the chart is counting and over what - "01 … 30" is a day number, a date or a
// bar index depending on who is looking, and an unlabelled value axis of a
// generation report could as easily be kWh as MWh.
//
// `bottom` and `left` in the margin are the room these titles sit in; a chart
// using them cannot keep the tight negative left margin the dashboard's inline
// charts use, or the rotated value-axis title is clipped at the card edge.
const CHART_MARGIN = { top: 14, right: 10, left: 8, bottom: 18 }

// Both titles take CHART_LABEL_COLOR - the same colour as the tick values -
// rather than the dimmer `--ge-chart-tick`. Measured on the live page, the
// dim token puts an axis title at 4.01:1 on the dark card and 4.51:1 on the
// light one, so the dark theme falls under the 4.5:1 that text needs and the
// light theme only just clears it. On CHART_LABEL_COLOR both read 11.94:1 and
// 17.20:1. The title is smaller than the ticks, which is enough to keep it
// subordinate without making it hard to read.
const xAxisTitle = value => ({
  value, position: 'insideBottom', offset: -12,
  fill: CHART_LABEL_COLOR, fontSize: 10,
})

const yAxisTitle = () => ({
  value: 'Generation (MWh)', angle: -90, position: 'insideLeft',
  // Centres the rotated title against the axis rather than the plot's top.
  style: { textAnchor: 'middle' },
  fill: CHART_LABEL_COLOR, fontSize: 10,
})

const TOOLTIP_STYLE = {
  background: 'rgb(var(--ge-elevated))',
  border: '1px solid rgb(var(--ge-border2))',
  borderRadius: 6,
}

const fmt = (v, dp = 3) =>
  v === null || v === undefined
    ? '—'
    : v.toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp })

/* ── Reading the sheet ────────────────────────────────────────────────────── */

// The inverters, taken from the sheet's own column list rather than named
// here. Whatever the backend declares is what gets charted, so a plant with
// six inverters needs no change on this side.
function inverters(sheet) {
  return (sheet?.columns || [])
    .filter(c => c.name.endsWith('_TODAY_GENERATION'))
    .map(c => ({
      name: c.name,
      device: c.name.replace(/_TODAY_GENERATION$/, ''),
      // "ICR1 INV1 Generation" → "ICR1 INV1"
      label: c.label.replace(/\s*Generation$/i, ''),
    }))
}

// One row's plant generation: the inverters that reported, added up.
//
// `missing` is carried rather than hidden. A sum over three of four machines
// is not the plant's output, and a bar that silently understates by a quarter
// is worse than one that says it is short.
function plantEnergy(row, invs) {
  let total = 0
  let missing = 0
  for (const inv of invs) {
    const v = row.values?.[inv.name]
    if (v === null || v === undefined) missing += 1
    else total += v
  }
  return missing === invs.length
    ? { value: null, missing }
    : { value: total, missing }
}

/* ── A month or a year: one bar a row ─────────────────────────────────────── */

// Shorten the row label for the axis. A month's rows are dates and only the
// day number varies; a year's are months and only the month name does.
function axisLabel(label, view) {
  if (view === 'yearly') return String(label).slice(0, 3)
  const m = /^(\d{2})-/.exec(String(label))
  return m ? m[1] : String(label)
}

const SeriesTooltip = ({ active, payload }) => {
  if (!active || !payload?.length) return null
  const p = payload[0]?.payload || {}
  return (
    <div style={TOOLTIP_STYLE} className="px-3 py-2">
      <p className="text-ge-text1 text-[11px] mb-0.5"><strong>{p.full}</strong></p>
      <p className="text-ge-text2 text-[10px]">
        Generation: <strong>{fmt(p.value)} MWh</strong>
      </p>
      {p.missing > 0 && (
        <p className="text-ge-warn text-[10px] mt-0.5">
          {p.missing} of {p.of} inverters did not report
        </p>
      )}
    </div>
  )
}

/** Plant generation for each row of a monthly or yearly sheet. */
export function PeriodGenerationChart({ sheet, view }) {
  const C = useChartColors()
  const invs = React.useMemo(() => inverters(sheet), [sheet])

  // Every row keeps its place on the axis, including the ones that archived
  // nothing. A day the historian missed carries `null`, which Recharts draws
  // as no bar at all - a gap in the row of columns, which is what it was.
  //
  // Dropping those rows instead would be worse than wrong, it would be
  // convincing: a December with one archived day came out as two very wide
  // bars spanning the plot, reading as a month that had two days in it. The
  // calendar is the x-axis, so the calendar is drawn whole.
  const data = React.useMemo(() => (sheet?.rows || []).map(r => {
    const { value, missing } = plantEnergy(r, invs)
    return { label: axisLabel(r.label, view), full: r.label, value, missing, of: invs.length }
  }), [sheet, invs, view])

  if (data.every(d => d.value === null)) {
    return <Empty>No generation archived for this period.</Empty>
  }

  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={data} margin={CHART_MARGIN}>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} vertical={false} />
        <XAxis dataKey="label" tick={TICK} axisLine={false} tickLine={false}
               interval={0}
               label={xAxisTitle(view === 'yearly' ? 'Month' : 'Day of Month')} />
        <YAxis tick={TICK} axisLine={false} tickLine={false}
               domain={[0, domainMax(data, 'value', 1.5)]}
               label={yAxisTitle()}
               tickFormatter={v => (v >= 1000 ? (v / 1000).toFixed(1) + 'k' : Math.round(v).toLocaleString())} />
        <Tooltip content={<SeriesTooltip />} cursor={{ fill: C.grid }} />
        <Bar dataKey="value" name="Generation" radius={[3, 3, 0, 0]}
             maxBarSize={MAX_BAR_PX}
             fillOpacity={0.85} isAnimationActive={false}>
          {data.map((d, i) => (
            // Amber where the row is short a machine - the figure is real but
            // it is not the whole plant.
            <Cell key={i} fill={d.missing > 0 ? C.amber : C.primary} />
          ))}
          {/* Every bar is labelled, a month's thirty included. The labels are
              rotated vertical and `columnValueLabel` shrinks the font by bar
              count, which is how the dashboard's own 31-day chart carries
              them. Hiding them past fourteen bars, as this did at first, left
              the MGR the one report of the three with no figures on its
              chart - the busiest one, where reading a value off a gridline is
              hardest. */}
          <LabelList dataKey="value"
                     content={columnValueLabel({ unit: 'MWh', barCount: data.length })} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  )
}

/* ── One day: which machine made what ─────────────────────────────────────── */

const InverterTooltip = ({ active, payload }) => {
  if (!active || !payload?.length) return null
  const p = payload[0]?.payload || {}
  return (
    <div style={TOOLTIP_STYLE} className="px-3 py-2">
      <p className="text-ge-text1 text-[11px] mb-0.5"><strong>{p.label}</strong></p>
      <p className="text-ge-text2 text-[10px]">
        Generation: <strong>{fmt(p.value)} MWh</strong>
      </p>
      {p.share !== null && (
        <p className="text-ge-text3 text-[10px]">{p.share.toFixed(1)}% of the day</p>
      )}
    </div>
  )
}

/** The day's generation, one bar per inverter. */
export function InverterDayChart({ sheet }) {
  const C = useChartColors()
  const invs = React.useMemo(() => inverters(sheet), [sheet])
  const row = sheet?.rows?.[0]

  const data = React.useMemo(() => {
    if (!row) return []
    const total = invs.reduce((a, i) => a + (row.values?.[i.name] ?? 0), 0)
    return invs
      .map(i => {
        const v = row.values?.[i.name]
        return {
          label: i.label,
          value: v ?? null,
          share: v !== null && v !== undefined && total > 0 ? (v / total) * 100 : null,
        }
      })
      .filter(d => d.value !== null)
  }, [row, invs])

  if (data.length === 0) return <Empty>No inverter reported on this day.</Empty>

  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={data} margin={CHART_MARGIN}>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} vertical={false} />
        <XAxis dataKey="label" tick={TICK} axisLine={false} tickLine={false} interval={0}
               label={xAxisTitle('Inverter')} />
        <YAxis tick={TICK} axisLine={false} tickLine={false}
               label={yAxisTitle()}
               domain={[0, domainMax(data, 'value', 1.5)]} />
        <Tooltip content={<InverterTooltip />} cursor={{ fill: C.grid }} />
        <Bar dataKey="value" name="Generation" fill={C.primary} radius={[3, 3, 0, 0]}
             maxBarSize={MAX_BAR_PX}
             fillOpacity={0.85} isAnimationActive={false}>
          <LabelList dataKey="value"
                     content={columnValueLabel({ unit: 'MWh', barCount: data.length })} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  )
}

/* ── One day: where the energy went ───────────────────────────────────────── */
//
// The plant's single line, as site.py records it (site.py:447-454):
//
//     ICR1 INV1 ┐
//     ICR1 INV2 ┼─► ICR1 bus ──► ICR1 OG meter ──► grid
//     ICR2 INV1 ┐      ▲
//     ICR2 INV2 ┼─► ICR2 bus ──┘  (via the ICR2 ICOG meter)
//
// ICR2 does NOT reach the grid on its own: it exports through ICR1's outgoing
// bay, which is why ICR1 OG is the plant meter and ICR2 ICOG is not. On
// 2026-11-20 ICR1 OG read 90.5 MWh against 39.2 at ICR2's ICOG and a 91.8 MWh
// inverter sum. Drawing those as two parallel feeds into the grid would double
// count ICR2 and overstate the plant by its whole ICR2 half.
//
// Every link below is a meter reading or an inverter counter. Nothing is
// inferred, and nothing is drawn where the reading is missing or impossible.

const PLANT_METER = 'ICR1_OG_MFM_TODAY_EXPORT'   // the whole plant's export
const ICR2_METER = 'ICR2_ICOG_MFM_TODAY_EXPORT'  // ICR2's feed INTO ICR1

// Meter TODAY columns are kWh; inverter generation is MWh. Both are stated in
// dgr_sheet.py and confirmed by reconciliation, so the conversion is a fact
// about the tags rather than a guess.
const toMWh = kwh => (kwh === null || kwh === undefined ? null : kwh / 1000)

function flowData(sheet) {
  const row = sheet?.rows?.[0]
  if (!row) return { ok: false, why: 'Nothing archived for this day.' }

  const invs = inverters(sheet)
  const legs = invs.map(i => ({ ...i, mwh: row.values?.[i.name] }))
  if (legs.some(l => l.mwh === null || l.mwh === undefined)) {
    return { ok: false, why: 'Not every inverter reported on this day, so the flow would not balance.' }
  }

  const exported = toMWh(row.values?.[PLANT_METER])
  const viaICR2 = toMWh(row.values?.[ICR2_METER])
  if (exported === null || viaICR2 === null) {
    return { ok: false, why: 'The export meters did not report on this day.' }
  }

  const generated = legs.reduce((a, l) => a + l.mwh, 0)
  if (generated <= 0) return { ok: false, why: 'No generation on this day.' }

  // The six days in this archive where the export meter reads several times
  // what the plant can make would draw energy appearing out of nowhere. A
  // diagram cannot caveat itself, so it is not drawn at all.
  if (exported > generated * 1.1 || exported <= 0) {
    return { ok: false, why: 'The export meter disagrees with the inverters on this day, so the flow is not drawn.' }
  }

  const icr1Legs = legs.filter(l => l.device.startsWith('ICR1'))
  const icr2Legs = legs.filter(l => l.device.startsWith('ICR2'))
  const icr2Gen = icr2Legs.reduce((a, l) => a + l.mwh, 0)

  // ICR2's meter reading zero on a day its inverters generated is not a
  // measurement of "nothing exported": the plant meter on those days agrees
  // with the inverters to within the usual 1.2-1.5%, so that energy plainly
  // DID reach the grid - ICR2's own meter just did not report it. Drawing a
  // zero band would state that ICR2 contributed nothing, contradicting its own
  // inverters. Five days in this archive are like this (26-10, 29-10, 10-11,
  // 25-11, 29-11), so it is not a rarity worth hand-waving.
  //
  // It is also what broke the diagram. A zero-value link collapses Recharts'
  // Sankey layout: every node came out zero-height at y=0 and its label drew
  // at y=-7, above the top of the SVG, leaving an empty card with two clipped
  // words in it. Refusing here is both the honest answer and the safe one.
  if (viaICR2 <= 0 && icr2Gen > 0) {
    return {
      ok: false,
      why: `The ICR2 export meter read zero on this day, though ICR2's inverters `
         + `generated ${icr2Gen.toFixed(1)} MWh, so its share of the flow is unknown.`,
    }
  }

  // A link of zero width cannot be drawn, and - as above - one zero link takes
  // the whole layout down with it. An inverter that genuinely made nothing
  // (one such day here, 25-10) is therefore left out of the diagram rather
  // than being allowed to flatten it. It is still counted in `generated` and
  // still has its own bar in the chart beside this one, at zero.
  const drawnLegs = legs.filter(l => l.mwh > 0)

  const order = [
    ...drawnLegs.map(l => ({ name: l.label, kind: 'inverter' })),
    { name: 'ICR2', kind: 'bus' },
    { name: 'ICR1', kind: 'bus' },
    { name: 'Grid export', kind: 'grid' },
  ]

  const wanted = [
    ...drawnLegs.filter(l => l.device.startsWith('ICR1'))
                .map(l => ({ from: l.label, to: 'ICR1', value: l.mwh })),
    ...drawnLegs.filter(l => l.device.startsWith('ICR2'))
                .map(l => ({ from: l.label, to: 'ICR2', value: l.mwh })),
    { from: 'ICR2', to: 'ICR1', value: viaICR2 },
    { from: 'ICR1', to: 'Grid export', value: exported },
  ].filter(l => l.value > 0)

  // A node with no link left is dropped too: Recharts walks the graph to work
  // out each node's depth, and one that nothing reaches has no depth to find.
  const used = new Set(wanted.flatMap(l => [l.from, l.to]))
  const nodes = order.filter(n => used.has(n.name))
  const idx = Object.fromEntries(nodes.map((n, i) => [n.name, i]))
  const links = wanted.map(l => ({ source: idx[l.from], target: idx[l.to], value: l.value }))

  if (!links.length) return { ok: false, why: 'Nothing measurable flowed on this day.' }

  return {
    ok: true,
    data: { nodes, links },
    generated,
    exported,
    loss: generated - exported,
    lossPct: ((generated - exported) / generated) * 100,
  }
}

function FlowNode({ x, y, width, height, index, payload, colors }) {
  const fill = payload.kind === 'grid' ? colors.primary
    : payload.kind === 'bus' ? colors.success
      : colors.neutral

  // Where the label goes. Every node that has something to its right gets its
  // label to the right - except a bus, because ICR1 sits directly against the
  // grid node and the two labels print over each other (ICR1 over "Grid
  // export"). A bus is labelled above its own bar instead, where nothing else
  // is competing for the space.
  const bus = payload.kind === 'bus'
  // A bus whose bar starts at the very top has no room above it, so that one
  // is labelled underneath rather than clipped by the plot edge.
  const below = bus && y < 14

  const tx = bus ? x + width / 2 : x + width + 6
  const ty = bus ? (below ? y + height + 11 : y - 5) : y + height / 2

  return (
    <Layer key={`node-${index}`}>
      <Rectangle x={x} y={y} width={width} height={height}
                 fill={fill} fillOpacity={0.9} radius={[2, 2, 2, 2]} />
      <text x={tx} y={ty}
            textAnchor={bus ? 'middle' : 'start'}
            dominantBaseline={bus ? 'auto' : 'middle'}
            fontSize={10}
            fill={CHART_LABEL_COLOR}>
        {payload.name}
      </text>
    </Layer>
  )
}

const FlowTooltip = ({ active, payload }) => {
  if (!active || !payload?.length) return null

  // Recharts hands the tooltip entry a ready-made `name` and `value`: for a
  // link, "ICR1 INV2 - ICR1" and its MWh; for a node, the node's own name.
  // Read from the ENTRY, not from `entry.payload` - that level holds the
  // drawing geometry (sourceX, linkWidth, …) and has no name on it at all,
  // which is what produced an empty bordered box hovering the ICR1 ribbon.
  //
  // A link is told apart by source/target, which live one level further in.
  const entry = payload[0] || {}
  const inner = entry.payload?.payload
  const isLink = !!inner && inner.source !== undefined && inner.target !== undefined
  const name = entry.name
  const value = typeof entry.value === 'number' ? entry.value : null

  // Nothing to say means nothing drawn. The chrome is only ever rendered
  // around real content, so a payload shape this does not recognise shows as
  // no tooltip rather than as an empty box the reader has to wonder about.
  if (!name && value === null) return null

  return (
    <div style={TOOLTIP_STYLE} className="px-3 py-2">
      {name && (
        <p className="text-ge-text1 text-[11px] mb-0.5">
          <strong>{isLink ? String(name).replace(' - ', ' → ') : name}</strong>
        </p>
      )}
      {value !== null && (
        <p className="text-ge-text2 text-[10px]">
          {fmt(value)} MWh{isLink ? '' : ' through this point'}
        </p>
      )}
    </div>
  )
}

/** The day's energy, from each inverter through its ICR to the grid. */
export function EnergyFlowChart({ sheet }) {
  const C = useChartColors()
  const flow = React.useMemo(() => flowData(sheet), [sheet])

  if (!flow.ok) return <Empty>{flow.why}</Empty>

  return (
    <div className="h-full flex flex-col">
      <div className="flex-1 min-h-0">
        <ResponsiveContainer width="100%" height="100%">
          <Sankey
            data={flow.data}
            nodePadding={26}
            nodeWidth={10}
            margin={{ top: 10, right: 92, bottom: 10, left: 8 }}
            link={{ stroke: C.primary, strokeOpacity: 0.18, fill: C.primary, fillOpacity: 0.22 }}
            node={<FlowNode colors={C} />}
            isAnimationActive={false}
          >
            <Tooltip content={<FlowTooltip />} />
          </Sankey>
        </ResponsiveContainer>
      </div>
      {/* The loss is 1-2%, which at this scale is a ribbon a pixel or two
          narrower - real, but not readable as a width. It is stated instead of
          being left to the eye. */}
      <div className="pt-1.5 text-[10px] text-ge-text3 text-center">
        {fmt(flow.generated)} MWh generated · {fmt(flow.exported)} MWh exported ·{' '}
        <span className="text-ge-text2">
          {fmt(flow.loss, 2)} MWh ({flow.lossPct.toFixed(1)}%) transformer and line loss
        </span>
      </div>
    </div>
  )
}

/* ── Shared ───────────────────────────────────────────────────────────────── */

function Empty({ children }) {
  return (
    <div className="h-full flex items-center justify-center text-center px-6">
      <span className="text-[11px] text-ge-text3">{children}</span>
    </div>
  )
}
