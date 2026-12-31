// src/components/Charts/index.jsx
import React from 'react'
import {
  LineChart, Line, BarChart, Bar, AreaChart, Area,
  ScatterChart, Scatter, XAxis, YAxis, CartesianGrid,
  Tooltip, Legend, ResponsiveContainer, ReferenceLine, Cell, LabelList,
} from 'recharts'
// Chart colours come from the palette at run time, not from a constant -
// see utils/chartColors.jsx for why Recharts cannot take the CSS variable
// directly. Each component calls the hook so it re-renders on a switch.
import { useChartColors } from '../../utils/chartColors'
import { columnValueLabel, domainMax, CHART_LABEL_COLOR } from '../../utils/chartValueLabel'

// Bar-chart axis ticks use the same bright, readable label colour as the bar value labels
// so all chart text is clearly legible on the dark background (client request). Line/area/
// scatter charts keep their existing muted ticks.
const BAR_TICK = { fill: CHART_LABEL_COLOR, fontSize: 10 }

// How thick a bar may get. Recharts divides the plot evenly between the
// categories, so a chart with few of them - seven days, four inverters - gives
// each bar a very wide slice and fills it. At full window width that made a
// day's column about 150px across: a slab rather than a bar, where the eye
// compares areas instead of heights and the chart reads as a block diagram.
//
// A CAP, not a fixed size: a busy month still shrinks its bars to fit, and
// only the sparse charts are held back. The chart keeps the full width of its
// card either way, with the spare space falling between the bars.
const MAX_BAR_PX = 48
// Laid on its side, so this is the bar's height. Smaller, because a horizontal
// chart's rows are stacked and a thick one pushes the rest off the card.
const MAX_BAR_PX_H = 26

const TOOLTIP_STYLE = {
  backgroundColor: 'rgb(var(--ge-card))',
  border: '1px solid rgb(var(--ge-border))',
  borderRadius: 6,
  fontSize: 11,
  fontFamily: 'IBM Plex Mono, monospace',
  color: 'rgb(var(--ge-text1))',
}

const CustomTooltip = ({ active, payload, label, unit = '' }) => {
  if (!active || !payload?.length) return null
  // A null value means the archive holds no reading for this point. Say so,
  // rather than printing "null MW" or a 0 that was never measured. Recharts
  // usually drops a null point from the payload before this runs, so the
  // hover over a gap shows nothing at all; this is the guard for when it
  // does not, so a gap can never be dressed up as a measurement.
  const known = payload.filter(p => p && p.value != null)
  if (!known.length) {
    return (
      <div style={TOOLTIP_STYLE} className="px-3 py-2">
        <p className="text-ge-text3 text-[10px] mb-1">{label}</p>
        <p className="text-ge-text3 text-[10px]">No reading</p>
      </div>
    )
  }
  return (
    <div style={TOOLTIP_STYLE} className="px-3 py-2">
      <p className="text-ge-text3 text-[10px] mb-1">{label}</p>
      {known.map((p, i) => (
        <p key={i} style={{ color: p.color }} className="text-xs">
          {p.name}: <strong>{typeof p.value === 'number' ? p.value.toLocaleString() : p.value}{unit}</strong>
        </p>
      ))}
    </div>
  )
}

// ── Power Trend Line Chart ────────────────────────────────────────────────────
//
// The backend hands this the whole generating day, 05:30 to 19:00 plant-local
// time, one point every half hour, with `power: null` wherever the archive has
// no reading. So the axis is the same width whatever the plant did, and the
// client can read the time of day straight off it.
//
// Labelling every other point - 05:30, 06:30 … 18:30 - is as many ticks as fit
// without them colliding, but on an even number of points that drops the last
// one, leaving the axis to read as though the day ended at 18:30. Appending
// 19:00 to that list does not work either: it lands half a slot after 18:30
// and the two labels print on top of each other.
//
// So the closing time takes that last tick instead of sitting beside it. The
// axis reads 05:30 … 17:30, 19:00: both ends of the generating day are named,
// which is what was asked for, at the cost of one wider gap at the right.
//
// `connectNulls` is left off on purpose - a missing minute breaks the line
// rather than being drawn across, because a straight segment over a gap is a
// claim about power that was never measured.

// The series carries a point a minute, so it cannot label every point. One tick
// an hour, on the same minute the window opens, keeps the axis reading exactly
// as it did at half-hourly resolution: 05:30, 06:30 ... 19:30.
const TICK_STEP_MIN = 60
const toMinutes = (label) => {
  const [h, m] = String(label).split(':').map(Number)
  return Number.isFinite(h) && Number.isFinite(m) ? h * 60 + m : null
}

export function PowerTrendChart({ data }) {
  const C = useChartColors()
  const ticks = React.useMemo(() => {
    const labels = (data || []).map(d => d.hour)
    const first = labels.length ? toMinutes(labels[0]) : null
    if (first == null) return []
    return labels.filter(l => {
      const m = toMinutes(l)
      return m != null && (m - first) % TICK_STEP_MIN === 0
    })
  }, [data])

  return (
    <ResponsiveContainer width="100%" height="100%">
      {/* right margin leaves room for the 19:30 tick, which would otherwise be
          clipped to "19:3" at the edge of the plotting area. bottom leaves room
          for the axis title below the tick labels. */}
      <AreaChart data={data} margin={{ top: 4, right: 18, left: -16, bottom: 16 }}>
        <defs>
          <linearGradient id="powerGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%"  stopColor={C.primary} stopOpacity={0.25} />
            <stop offset="95%" stopColor={C.primary} stopOpacity={0}    />
          </linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} />
        <XAxis dataKey="hour" tick={{ fill: C.text3, fontSize: 10 }} axisLine={false} tickLine={false}
               ticks={ticks} interval={0} minTickGap={0}
               label={{ value: 'Time', position: 'insideBottom', offset: -12,
                        fill: C.text3, fontSize: 10 }} />
        <YAxis tick={{ fill: C.text3, fontSize: 10 }} axisLine={false} tickLine={false}
               tickFormatter={v => `${v}MW`} />
        <Tooltip content={<CustomTooltip unit=" MW" />} />
        <Area type="monotone" dataKey="power" name="Power" stroke={C.primary}
              fill="url(#powerGrad)" strokeWidth={2} dot={false} />
      </AreaChart>
    </ResponsiveContainer>
  )
}

// ── Daily Energy Bar Chart (MWh/day, last 7 days) ──────────────────────────────
export function DailyEnergyChart({ data }) {
  const C = useChartColors()
  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={data} margin={{ top: 10, right: 8, left: -16, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} vertical={false} />
        <XAxis dataKey="label" tick={BAR_TICK} axisLine={false} tickLine={false} />
        <YAxis tick={BAR_TICK} axisLine={false} tickLine={false}
               domain={[0, domainMax(data, 'value', 1.5)]}
               tickFormatter={v => (v >= 1000 ? (v / 1000).toFixed(1) + 'k' : Math.round(v).toLocaleString())} />
        <Tooltip content={<CustomTooltip unit=" MWh" />} />
        {/* Permanent value label on every day's bar (visible without hovering). */}
        <Bar dataKey="value" name="Energy" fill={C.primary} radius={[3,3,0,0]}
             maxBarSize={MAX_BAR_PX}
             fillOpacity={0.85} isAnimationActive={false}>
          <LabelList dataKey="value" content={columnValueLabel({ unit: 'MWh', barCount: data?.length || 0 })} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  )
}

// ── Irradiance vs Power Scatter (one point per inverter, live) ────────────────
const IrrPowerTooltip = ({ active, payload }) => {
  if (!active || !payload?.length) return null
  const p = payload[0]?.payload || {}
  return (
    <div style={TOOLTIP_STYLE} className="px-3 py-2">
      {p.name && <p className="text-ge-text1 text-[11px] mb-0.5"><strong>{p.name}</strong></p>}
      <p className="text-ge-text3 text-[10px]">Irradiance: <strong>{Number(p.irr ?? 0).toLocaleString()} W/m²</strong></p>
      <p className="text-ge-accent text-[10px]">Active Power: <strong>{Number(p.pwr ?? 0).toFixed(3)} MW</strong></p>
    </div>
  )
}

export function IrradiancePowerChart({ data }) {
  const C = useChartColors()
  return (
    <ResponsiveContainer width="100%" height="100%">
      <ScatterChart margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} />
        <XAxis type="number" dataKey="irr" name="Irradiance" unit=" W/m²"
               domain={[0, (max) => Math.ceil((max + 60) / 50) * 50]}
               tick={{ fill: C.text3, fontSize: 10 }} axisLine={false} tickLine={false} />
        <YAxis type="number" dataKey="pwr" name="Power" unit=" MW"
               tick={{ fill: C.text3, fontSize: 10 }} axisLine={false} tickLine={false} />
        <Tooltip cursor={{ strokeDasharray: '3 3' }} content={<IrrPowerTooltip />} />
        <Scatter name="Irradiance vs Power" data={data} fill={C.primary} fillOpacity={0.7} />
      </ScatterChart>
    </ResponsiveContainer>
  )
}

// ── PR vs Irradiance Dual Axis ────────────────────────────────────────────────
export function PRIrradianceChart({ data }) {
  const C = useChartColors()
  return (
    <ResponsiveContainer width="100%" height="100%">
      <LineChart data={data} margin={{ top: 4, right: 40, left: -16, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} />
        <XAxis dataKey="hour" tick={{ fill: C.text3, fontSize: 10 }} axisLine={false} tickLine={false} />
        <YAxis yAxisId="left"  tick={{ fill: C.text3, fontSize: 10 }} axisLine={false} tickLine={false}
               tickFormatter={v => v+'%'} domain={[70, 90]} />
        <YAxis yAxisId="right" orientation="right" tick={{ fill: C.amber, fontSize: 10 }}
               axisLine={false} tickLine={false} />
        <Tooltip content={<CustomTooltip />} />
        <Line yAxisId="left"  type="monotone" dataKey="pr"  name="PR (%)"
              stroke={C.primary} strokeWidth={2} dot={false} />
        <Line yAxisId="right" type="monotone" dataKey="irr" name="Irradiance"
              stroke={C.amber} strokeWidth={1.5} strokeDasharray="4 4" dot={false} />
      </LineChart>
    </ResponsiveContainer>
  )
}

// ── Inverter Comparison Horizontal Bar ────────────────────────────────────────
export function InverterComparisonChart({ data }) {
  const C = useChartColors()
  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={data} layout="vertical" margin={{ top: 4, right: 24, left: 20, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} horizontal={false} />
        <XAxis type="number" tick={BAR_TICK} axisLine={false} tickLine={false}
               tickFormatter={v => `${v}MW`} />
        <YAxis type="category" dataKey="id" tick={{ ...BAR_TICK, fontSize: 11 }}
               axisLine={false} tickLine={false} />
        <Tooltip content={<CustomTooltip unit=" MW" />} />
        <Bar dataKey="power" name="Output" fill={C.primary} radius={[0,3,3,0]}
             maxBarSize={MAX_BAR_PX_H} fillOpacity={0.85} />
      </BarChart>
    </ResponsiveContainer>
  )
}

// ── Weekly Energy Area ─────────────────────────────────────────────────────────
export function WeeklyEnergyChart({ data }) {
  const C = useChartColors()
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={data} margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
        <defs>
          <linearGradient id="weekGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%"  stopColor={C.primary} stopOpacity={0.2} />
            <stop offset="95%" stopColor={C.primary} stopOpacity={0}   />
          </linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} />
        <XAxis dataKey="label" tick={{ fill: C.text3, fontSize: 10 }} axisLine={false} tickLine={false} />
        <YAxis tick={{ fill: C.text3, fontSize: 10 }} axisLine={false} tickLine={false}
               tickFormatter={v => (v/1000).toFixed(1)+'k'} />
        <Tooltip content={<CustomTooltip unit=" MWh" />} />
        <ReferenceLine y={8000} stroke={C.amber} strokeDasharray="4 4" strokeWidth={1} label={false} />
        <Area type="monotone" dataKey="value" name="Energy" stroke={C.primary}
              fill="url(#weekGrad)" strokeWidth={2} dot={{ r: 3, fill: C.primary }} />
      </AreaChart>
    </ResponsiveContainer>
  )
}

// ── Monthly Energy Bar ─────────────────────────────────────────────────────────
export function MonthlyEnergyChart({ data, currentMonth = 0 }) {
  const C = useChartColors()
  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={data} margin={{ top: 10, right: 8, left: -16, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={C.grid} vertical={false} />
        <XAxis dataKey="label" tick={BAR_TICK} axisLine={false} tickLine={false} />
        <YAxis tick={BAR_TICK} axisLine={false} tickLine={false}
               domain={[0, domainMax(data, 'value', 1.5)]}
               tickFormatter={v => (v >= 1000 ? (v / 1000).toFixed(1) + 'k' : Math.round(v).toLocaleString())} />
        <Tooltip content={<CustomTooltip unit=" MWh" />} cursor={{ fill: 'rgba(255,255,255,0.04)' }} />
        <Bar dataKey="value" name="Energy" radius={[4, 4, 0, 0]}
             maxBarSize={MAX_BAR_PX} isAnimationActive={false}>
          {data.map((d, i) => (
            // Highlight the current production month (brighter blue), others accent.
            <Cell key={i} fill={d.month === currentMonth ? C.primary : C.neutral}
                  fillOpacity={d.month === currentMonth ? 1 : 0.7} />
          ))}
          {/* Permanent value label on every month's bar (visible without hovering). */}
          <LabelList dataKey="value" content={columnValueLabel({ unit: 'MWh', barCount: data?.length || 0 })} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  )
}
