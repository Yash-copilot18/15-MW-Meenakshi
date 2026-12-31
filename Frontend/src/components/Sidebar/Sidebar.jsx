// src/components/Sidebar/Sidebar.jsx
import React from 'react'
import { NavLink } from 'react-router-dom'
import {
  MdDashboard, MdBarChart, MdAssignment,
  MdSettings, MdChevronLeft, MdChevronRight } from 'react-icons/md'
import { useApp } from '../../utils/AppContext'

// Flat navigation: every page is its own entry, grouped by heading. No nesting
// and no disclosure control, so each destination is one click from anywhere.
//
// "Reports" is the report builder (Report Automation) at /reports — a direct
// item rather than a parent, so the page it used to sit under is now the page
// itself.
//
// Several entries from the reference layout are deliberately absent. This plant
// has no generation forecast — the archive starts 2026-10-22, too short for the
// model to be validated honestly — and no user management. A menu item for
// either would be a promise the application cannot keep, so ADMIN has nothing
// in it and does not render.
//
// Analytics, Preconfigured Reports and Scheduled Reports were removed from the
// UI. Their routes are gone with them, so the paths no longer resolve and fall
// through to the Dashboard. MONITORING now has no items and does not render.
//
// `hidden: true` keeps an item out of the sidebar while leaving its route
// reachable by URL.
const NAV_ITEMS = [
  { label: 'Dashboard',             path: '/dashboard',     icon: MdDashboard, group: 'Operations' },
  { label: 'Reports',               path: '/reports',       icon: MdBarChart,  group: 'Operations' },
  { label: 'DGR Reports',           path: '/dgr',           icon: MdAssignment, group: 'Operations' },
  { label: 'Settings',              path: '/settings',      icon: MdSettings,  group: 'Admin', hidden: true },
]

// A heading with no visible items is skipped, so ADMIN disappears rather than
// sitting empty.
const GROUPS = ['Operations', 'Monitoring', 'Admin']

export default function Sidebar() {
  const { sidebarCollapsed, setSidebarCollapsed } = useApp()

  return (
    <aside
      className={`flex flex-col bg-ge-shell border-r border-ge-shellborder flex-shrink-0 z-10 transition-all duration-250 ${
        sidebarCollapsed ? 'w-14' : 'w-[220px]'
      }`}
    >
      {/* Logo — ACE RenewTech, hard against the left edge of the window, with Trinity
          Touch hard against the right edge of the Header. The two are rendered at the
          SAME height (h-9) so they read as a matched pair across the top of the page.

          It is `ace-renewtech-logo-tight.png`, not `ace-renewtech-logo.png`. The original
          is a white tile whose artwork only occupies the middle 55% of its height - about
          a quarter of the image is blank white above and below the mark. Giving both files
          the same CSS height would therefore have drawn ACE's wordmark noticeably smaller
          than Trinity's, matching the boxes but not the logos. The tight copy is that same
          artwork with the blank margin cropped off and nothing else changed, so equal
          height now means equal size on screen. The original file is untouched beside it;
          point `src` back at it to undo this.

          The PNG carries its own opaque white background, so no chip or padding is added
          around it, and object-contain keeps the proportions. */}
      <div className={`flex items-center border-b border-ge-shellborder min-h-[52px] ${sidebarCollapsed ? 'justify-center px-2' : 'pl-3 pr-2'}`}>
        <img
          src="/ace-renewtech-logo-tight.png"
          alt="ACE RenewTech"
          className={`object-contain ${sidebarCollapsed ? 'h-6 w-10' : 'h-9 max-w-full'}`}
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
                <div className="px-4 py-1.5 text-[9px] font-semibold text-ge-shellmuted uppercase tracking-widest">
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
      <div className="p-3 border-t border-ge-shellborder">
        <button
          onClick={() => setSidebarCollapsed(s => !s)}
          className="w-full flex items-center justify-center gap-1.5 py-1.5 bg-ge-shell2
                     border border-ge-shellborder rounded-md text-ge-shellmuted text-xs
                     hover:text-ge-shelltext transition-all"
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
