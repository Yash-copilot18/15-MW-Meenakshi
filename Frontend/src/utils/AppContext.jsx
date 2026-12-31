// src/utils/AppContext.jsx
import React, { createContext, useContext, useState, useCallback, useRef, useEffect } from 'react'

const AppContext = createContext(null)

function getInitials(name) {
  return name
    .split(' ')
    .map(w => w[0])
    .join('')
    .toUpperCase()
    .slice(0, 2)
}

const REPORT_RANGE_KEY = 'ge_report_date_range'

// A range is usable only when both ends parse as a real date/time and From is not
// after To. Compared as strings: 'YYYY-MM-DDTHH:mm' sorts chronologically, so no Date
// object (and no timezone) is involved.
const RANGE_VALUE_RE = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?$/
export function isValidRange(from, to) {
  if (!from || !to) return false
  if (!RANGE_VALUE_RE.test(from) || !RANGE_VALUE_RE.test(to)) return false
  return from <= to
}

function loadReportDateRange() {
  try {
    const raw = localStorage.getItem(REPORT_RANGE_KEY)
    if (raw) {
      const v = JSON.parse(raw)
      if (v && v.from && v.to) return v
    }
  } catch {}
  return null                      // nothing stored → Analytics uses its own default
}

function loadUserProfile() {
  try {
    const raw = localStorage.getItem('ge_user_profile')
    if (raw) return JSON.parse(raw)
  } catch {}
  return { name: 'Plant Admin', email: 'admin@trinitytouch.com', initials: 'PA' }
}

// ── Palette ──────────────────────────────────────────────────────────────────
//
// The dashboard's colours, as the client chose them. The values themselves
// live in index.css, one block per palette per light/dark mode; this names
// which block is on.
//
// Green is it. There is no picker: the client asked for one palette, not a
// choice, and a control that lets an operator repaint a plant display is a
// way for two people to describe the same screen differently.
//
// The crimson palette from the earlier round is still in index.css, unused.
// To go back to it, change this one line to 'crimson' - that palette writes
// no class, so it is what the bare `:root` / `html:not(.dark)` blocks
// describe. Nothing else needs touching.
const PALETTE = 'blue'

// Every palette this app knows a stylesheet block for. Only used to clear the
// class before setting it, so a change can never leave two of them fighting
// on specificity.
const KNOWN_PALETTES = ['crimson', 'green', 'blue']

export function AppProvider({ children }) {
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [toasts, setToasts] = useState([])
  const [modalState, setModalState] = useState({ open: false, title: '', content: null })

  // ── Theme ──────────────────────────────────────────────────────────────────
  //
  // Light or dark, which the viewer chooses and which is remembered. The
  // palette is not a choice - see PALETTE above.
  const [theme, setTheme] = useState(
    () => localStorage.getItem('ge_theme') || 'dark'
  )

  useEffect(() => {
    localStorage.setItem('ge_theme', theme)
    if (theme === 'dark') {
      document.documentElement.classList.add('dark')
    } else {
      document.documentElement.classList.remove('dark')
    }
  }, [theme])

  // Written once, on mount. Nothing is read from storage: a palette briefly
  // offered as a picker left `ge_palette` behind in some browsers, and a
  // stale value there must not pin anyone to the old colours.
  useEffect(() => {
    const root = document.documentElement
    KNOWN_PALETTES.forEach(id => root.classList.remove(`palette-${id}`))
    if (PALETTE !== 'crimson') root.classList.add(`palette-${PALETTE}`)
    localStorage.removeItem('ge_palette')
  }, [])

  const toggleTheme = useCallback(() => {
    setTheme(t => (t === 'dark' ? 'light' : 'dark'))
  }, [])

  // ── User Profile ───────────────────────────────────────────────────────────
  const [userProfile, setUserProfileState] = useState(loadUserProfile)

  const updateUserProfile = useCallback((partial) => {
    setUserProfileState(prev => {
      const next = { ...prev, ...partial }
      if (!next.initials) next.initials = getInitials(next.name || 'KA')
      localStorage.setItem('ge_user_profile', JSON.stringify(next))
      return next
    })
  }, [])

  // ── Shared report date range (Reports → Analytics) ─────────────────────────
  // The From/To the user picked on the Reports page, published here so Analytics
  // opens on the SAME range without either page importing the other. Stored as the
  // Reports page's own 'YYYY-MM-DDTHH:mm' strings — its formatting is unchanged, and
  // consumers that only need the day (Analytics uses <input type="date">) take the
  // date part. Persisted like the theme/profile above so a browser reload restores
  // it; when nothing is stored the value is null and Analytics keeps its own default.
  const [reportDateRange, setReportDateRangeState] = useState(loadReportDateRange)

  // Publishing is guarded so only a COMPLETE, ordered range is ever shared: a
  // <input type="datetime-local"> reports '' (or a partial value) while the user is
  // still filling it in, and From can momentarily exceed To when only one end has
  // been updated. Rejecting those here — at the single writer — means consumers never
  // have to defend against a half-typed or backwards range, and no request is ever
  // issued for one. An unchanged range returns the previous object so nothing
  // re-renders.
  const setReportDateRange = useCallback((from, to) => {
    if (!isValidRange(from, to)) return
    setReportDateRangeState(prev => {
      if (prev && prev.from === from && prev.to === to) return prev   // no-op re-render
      const next = { from, to }
      try { localStorage.setItem(REPORT_RANGE_KEY, JSON.stringify(next)) } catch {}
      return next
    })
  }, [])

  // ── Page Refresh Registry ──────────────────────────────────────────────────
  // Pages register an async refresh fn; Header calls triggerRefresh()
  const refreshFnRef = useRef(null)
  const [refreshing, setRefreshing] = useState(false)

  const registerRefresh = useCallback((fn) => {
    refreshFnRef.current = fn
  }, [])

  const triggerRefresh = useCallback(async () => {
    if (!refreshFnRef.current) return
    setRefreshing(true)
    try {
      await refreshFnRef.current()
    } finally {
      setRefreshing(false)
    }
  }, [])

  // ── Toast ──────────────────────────────────────────────────────────────────
  const toastSeq = useRef(0)
  const showToast = useCallback((msg, type = 'success') => {
    // Monotonic unique id — Date.now() alone collides for toasts fired in the
    // same millisecond, causing React "two children with the same key" warnings.
    const id = `${Date.now()}-${toastSeq.current++}`
    setToasts(prev => [...prev, { id, msg, type }])
    setTimeout(() => setToasts(prev => prev.filter(t => t.id !== id)), 3000)
  }, [])

  // ── Modal ──────────────────────────────────────────────────────────────────
  const openModal = useCallback((title, content) => {
    setModalState({ open: true, title, content })
  }, [])

  const closeModal = useCallback(() => {
    setModalState(s => ({ ...s, open: false }))
  }, [])

  return (
    <AppContext.Provider value={{
      sidebarCollapsed, setSidebarCollapsed,
      toasts, showToast,
      modalState, openModal, closeModal,
      theme, toggleTheme,
      userProfile, updateUserProfile,
      reportDateRange, setReportDateRange,
      refreshing, registerRefresh, triggerRefresh,
    }}>
      {children}
    </AppContext.Provider>
  )
}

export const useApp = () => useContext(AppContext)
