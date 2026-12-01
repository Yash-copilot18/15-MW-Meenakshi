import React, { Suspense, lazy } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
import { Spinner } from '../components/Common'

// Pages are code-split so opening the Dashboard does not also download the Excel
// writer and the PDF stack. Dashboard is the landing route and so is NOT lazy:
// splitting it would only add a round trip before the first paint.
//
// This site serves the Dashboard and the Reports. The other pages from the shared
// UI are not routed here because this plant has no equipment behind them — no
// plant controller to trend, no tracker rows, no alarm log — and a menu entry
// that opens an empty page is worse than no entry. Settings stays, since it is
// about the application rather than the plant.
import Dashboard from '../pages/Dashboard/Dashboard'

const Reports  = lazy(() => import('../pages/Reports/Reports'))
const Settings = lazy(() => import('../pages/Settings/Settings'))

/** Shown for the moment a page's chunk is in flight. */
function PageLoading() {
  return (
    <div className="flex items-center justify-center gap-2 py-20 text-ge-text3 text-[12px]">
      <Spinner size={14} /> Loading…
    </div>
  )
}

export default function AppRoutes() {
  return (
    <Suspense fallback={<PageLoading />}>
      <Routes>
        <Route path="/"          element={<Navigate to="/dashboard" replace />} />
        <Route path="/dashboard" element={<Dashboard />} />
        <Route path="/reports"   element={<Reports />} />
        <Route path="/settings"  element={<Settings />} />
        <Route path="*"          element={<Navigate to="/dashboard" replace />} />
      </Routes>
    </Suspense>
  )
}
