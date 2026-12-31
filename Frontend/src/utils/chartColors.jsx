// src/utils/chartColors.jsx
//
// Chart colours, read from the palette rather than hard-coded.
//
// Recharts takes colours as VALUES, not as classes - `stroke="#d4506f"`, not
// `className="stroke-ge-accent"` - so a chart cannot pick up a palette switch
// the way the rest of the UI does. Nor can it be handed `var(--ge-chart-...)`:
// an SVG presentation attribute does not resolve custom properties, which is
// the same trap `chartValueLabel.jsx` documents for `fill`.
//
// So the values are read out of the document with `getComputedStyle`, which
// resolves them properly, and re-read whenever the class list on <html>
// changes - that being exactly what a palette or mode switch does. A
// MutationObserver rather than the app context, so a chart can use this
// without being wired to a provider, and so chart capture and the PDF export
// can call the plain reader outside React.
//
// WHY A CHART COLOUR IS NOT THE UI ACCENT
//
// A UI accent sits on one plane and is chosen for it. A chart series sits on
// the card plane of BOTH modes and has to clear 3:1 - the WCAG floor for a
// graphical element - on each. The brand crimson #b63150 is 5.9:1 on white
// and 2.4:1 on the dark card; the green accent #00ED64 is 9.8:1 on the dark
// card and 1.6:1 on white. Neither survives both. The `--ge-chart-*` tokens
// in index.css are the versions that do, measured per palette:
//
//   crimson                          green
//              dark   light                     dark   light
//     primary   3.2     4.1            primary   3.8     3.3
//     neutral   3.9     3.4            neutral   3.5     3.6
//     amber     4.0     3.3            amber     4.1     3.0
//     danger    3.5     3.7            danger    3.4     3.7
//     success   4.3     3.1            success   4.1     3.1
//
// Re-measure if a card plane moves: raising it costs every row.

import { useEffect, useState } from 'react'

const TOKENS = {
  primary: '--ge-chart-primary',
  neutral: '--ge-chart-neutral',
  amber:   '--ge-chart-amber',
  danger:  '--ge-chart-danger',
  success: '--ge-chart-success',
  text3:   '--ge-chart-tick',
  grid:    '--ge-chart-grid',
}

// Used before the document can be read, and if a token is ever missing. These
// are the BLUE dark values, matching the palette index.html sets, so even a
// fallback render is the right colour. Change these with the palette - a stale
// fallback here shows up only in the first frame, which is exactly where it is
// hardest to notice and most jarring when it flashes the old brand.
export const FALLBACK_CHART_COLORS = {
  primary: '#4c8dff',
  neutral: '#8e9196',
  amber:   '#c08b3a',
  danger:  '#e15561',
  success: '#28a776',
  text3:   '#a6a9ae',
  grid:    'rgba(166,169,174,0.20)',
}

/** The current palette's chart colours, resolved to real values. */
export function readChartColors() {
  if (typeof document === 'undefined') return FALLBACK_CHART_COLORS
  const css = getComputedStyle(document.documentElement)
  const out = {}
  for (const [key, token] of Object.entries(TOKENS)) {
    const v = css.getPropertyValue(token).trim()
    out[key] = v || FALLBACK_CHART_COLORS[key]
  }
  return out
}

/** The same, re-read whenever the palette or the light/dark mode changes. */
export function useChartColors() {
  const [colors, setColors] = useState(readChartColors)

  useEffect(() => {
    // The first read happened during render, before the palette effect in
    // AppContext had put its class on <html>. Read again now that it has.
    setColors(readChartColors())

    const root = document.documentElement
    const observer = new MutationObserver(() => setColors(readChartColors()))
    observer.observe(root, { attributes: true, attributeFilter: ['class'] })
    return () => observer.disconnect()
  }, [])

  return colors
}
