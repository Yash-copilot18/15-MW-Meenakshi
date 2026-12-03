// src/components/Sidebar/Sidebar.jsx
import React from 'react'
import { NavLink } from 'react-router-dom'
import {
  MdDashboard, MdBarChart, MdAssignment, MdAnalytics, MdTune, MdSchedule,
  MdSettings, MdChevronLeft, MdChevronRight } from 'react-icons/md'
import { useApp } from '../../utils/AppContext'

// Flat navigation: every page is its own entry, grouped by heading. No nesting
// and no disclosure control, so each destination is one click from anywhere.
//
// "Reports" is the report builder (Report Automation) at /reports — a direct
// item rather than a parent, so the page it used to sit under is now the page
// itself.
//
// Two entries from the reference layout are deliberately absent. This plant has
// no generation forecast — the archive starts 2026-10-22, too short for the
// model to be validated honestly — and no user management. A menu item for
// either would be a promise the application cannot keep, so ADMIN has nothing
// in it and does not render.
//
// `hidden: true` keeps an item out of the sidebar while leaving its route
// reachable by URL.
const NAV_ITEMS = [
  { label: 'Dashboard',             path: '/dashboard',     icon: MdDashboard, group: 'Operations' },
  { label: 'Reports',               path: '/reports',       icon: MdBarChart,  group: 'Operations' },
  { label: 'DGR Reports',           path: '/dgr',           icon: MdAssignment, group: 'Operations' },
  { label: 'Analytics',             path: '/analytics',     icon: MdAnalytics, group: 'Operations' },
  { label: 'Preconfigured Reports', path: '/preconfigured', icon: MdTune,      group: 'Operations' },
  { label: 'Scheduled Reports',     path: '/scheduled',     icon: MdSchedule,  group: 'Monitoring' },
  { label: 'Settings',              path: '/settings',      icon: MdSettings,  group: 'Admin', hidden: true },
]

// A heading with no visible items is skipped, so ADMIN disappears rather than
// sitting empty.
const GROUPS = ['Operations', 'Monitoring', 'Admin']

export default function Sidebar() {
  const { sidebarCollapsed, setSidebarCollapsed } = useApp()

  return (
    <aside
      className={`flex flex-col bg-ge-dark border-r border-ge-border flex-shrink-0 z-10 transition-all duration-250 ${
        sidebarCollapsed ? 'w-14' : 'w-[220px]'
      }`}
    >
      {/* Logo — the ACE RenewTech image (public/ace-renewtech-logo.png). The PNG already
          carries its OWN opaque white background, so no extra chip/background/padding is
          added around it — it sits flush in the 52px header area, sized to fill it neatly.
          object-contain preserves the original proportions (no stretch/crop). Rendered from
          the shared Sidebar, so the spacing is identical on every page. Trinity Touch now
          sits in the top-right corner of the Header instead. */}
      <div className={`flex items-center border-b border-ge-border min-h-[52px] ${sidebarCollapsed ? 'justify-center px-2' : 'px-4'}`}>
        <img
          src="/ace-renewtech-logo.png"
          alt="ACE RenewTech"
          className={`object-contain ${sidebarCollapsed ? 'h-8 w-10' : 'h-11 max-w-full'}`}
        />
      </div>

      {/* Nav */}
      <nav className="flex-1 overflow-y-auto py-2">
        {GROUPS.map(group => {
          const items = NAV_ITEMS.filter(i => i.group === group && !i.hidden)
          if (items.length === 0) return null
          return (
            <div key={group} className="py-1">
              {!sidebarCollapsed && (
                <div className="px-4 py-1.5 text-[9px] font-semibold text-ge-text3 uppercase tracking-widest">
                  {group}
                </div>
              )}
              {items.map(item => (
                <NavLink
                  key={item.path}
                  to={item.path}
                  className={({ isActive }) =>
                    'nav-item' + (isActive ? ' active' : '') +
                    (sidebarCollapsed ? ' justify-center px-0' : '')
                  }
                  title={sidebarCollapsed ? item.label : undefined}
                >
                  <item.icon className="text-[17px] flex-shrink-0" />
                  {!sidebarCollapsed && (
                    <span className="text-[13px] truncate">{item.label}</span>
                  )}
                </NavLink>
              ))}
            </div>
          )
        })}
      </nav>

      {/* Collapse button */}
      <div className="p-3 border-t border-ge-border">
        <button
          onClick={() => setSidebarCollapsed(s => !s)}
          className="w-full flex items-center justify-center gap-1.5 py-1.5 bg-ge-surface
                     border border-ge-border rounded-md text-ge-text2 text-xs
                     hover:bg-ge-elevated hover:text-ge-text1 transition-all"
        >
          {sidebarCollapsed
            ? <MdChevronRight className="text-base" />
            : <><MdChevronLeft className="text-base" /><span>Collapse</span></>
          }
        </button>
      </div>
    </aside>
  )
}
