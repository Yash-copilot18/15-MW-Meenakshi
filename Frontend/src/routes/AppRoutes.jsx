import React, { Suspense, lazy } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
import { Spinner } from '../components/Common'

// Pages are code-split so opening the Dashboard does not also download the Excel
// writer and the PDF stack. Dashboard is the landing route and so is NOT lazy:
// splitting it would only add a round trip before the first paint.
//
// Settings has no sidebar entry but keeps its route, so a bookmarked URL still
// works. Everything else here is reachable from the sidebar.
import Dashboard from '../pages/Dashboard/Dashboard'

const Reports       = lazy(() => import('../pages/Reports/Reports'))
const DGRReports    = lazy(() => import('../pages/DGRReports/DGRReports'))
const Analytics     = lazy(() => import('../pages/Analytics/Analytics'))
const Preconfigured = lazy(() => import('../pages/Preconfigured/Preconfigured'))
const Scheduled     = lazy(() => import('../pages/Scheduled/Scheduled'))
const Settings      = lazy(() => import('../pages/Settings/Settings'))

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
        <Route path="/"              element={<Navigate to="/dashboard" replace />} />
        <Route path="/dashboard"     element={<Dashboard />} />
        <Route path="/reports"       element={<Reports />} />
        <Route path="/dgr"           element={<DGRReports />} />
        <Route path="/analytics"     element={<Analytics />} />
        <Route path="/preconfigured" element={<Preconfigured />} />
        <Route path="/scheduled"     element={<Scheduled />} />
        <Route path="/settings"      element={<Settings />} />
        <Route path="*"              element={<Navigate to="/dashboard" replace />} />
      </Routes>
    </Suspense>
  )
}
