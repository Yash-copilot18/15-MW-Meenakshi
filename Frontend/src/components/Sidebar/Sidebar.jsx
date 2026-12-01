// src/components/Sidebar/Sidebar.jsx
import React from 'react'
import { NavLink, useLocation } from 'react-router-dom'
import {
  MdDashboard, MdBarChart, MdAssignment, MdAnalytics, MdTune, MdSchedule,
  MdSettings, MdChevronLeft, MdChevronRight, MdExpandMore, MdExpandLess } from 'react-icons/md'
import { useApp } from '../../utils/AppContext'

// A nav entry is either a link or a group of links. `hidden: true` keeps an item
// out of the sidebar while leaving its route reachable by URL.
//
// Reporting is a group rather than five siblings because the four report pages
// are variations on one job, and a flat list of five would read as five
// unrelated destinations. Report Automation - the existing builder - is the
// first child, so nothing that worked before is now harder to reach.
const NAV_ITEMS = [
  { label: 'Dashboard', path: '/dashboard', icon: MdDashboard, group: 'Operations' },
  {
    label: 'Reports', icon: MdBarChart, group: 'Operations',
    children: [
      { label: 'Report Automation',     path: '/reports',       icon: MdBarChart },
      { label: 'DGR Report',            path: '/dgr',           icon: MdAssignment },
      { label: 'Analytics',             path: '/analytics',     icon: MdAnalytics },
      { label: 'Preconfigured Reports', path: '/preconfigured', icon: MdTune },
      { label: 'Scheduled Reports',     path: '/scheduled',     icon: MdSchedule },
    ],
  },
  { label: 'Settings', path: '/settings', icon: MdSettings, group: 'Admin', hidden: true },
]

const GROUPS = ['Operations', 'Monitoring', 'Admin']

/** An expandable group of links. */
function NavGroup({ item, collapsed }) {
  const { pathname } = useLocation()
  const childActive = item.children.some(c => pathname.startsWith(c.path))

  // Open when one of its pages is showing, and otherwise remembered per session.
  // A group that shut itself every time you navigated inside it would fight the
  // person using it.
  const [open, setOpen] = React.useState(childActive)
  React.useEffect(() => { if (childActive) setOpen(true) }, [childActive])

  // Collapsed to the icon rail there is no room for a disclosure, so the group
  // renders as its children's icons - still one click to every page.
  if (collapsed) {
    return (
      <div className="py-0.5">
        {item.children.map(c => (
          <NavLink
            key={c.path}
            to={c.path}
            className={({ isActive }) => 'nav-item justify-center px-0' + (isActive ? ' active' : '')}
            title={c.label}
          >
            <c.icon className="text-[17px] flex-shrink-0" />
          </NavLink>
        ))}
      </div>
    )
  }

  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        aria-expanded={open}
        className={'nav-item w-full text-left' + (childActive && !open ? ' active' : '')}
      >
        <item.icon className="text-[17px] flex-shrink-0" />
        <span className="text-[13px] truncate flex-1">{item.label}</span>
        {open
          ? <MdExpandLess className="text-[16px] flex-shrink-0 opacity-70" />
          : <MdExpandMore className="text-[16px] flex-shrink-0 opacity-70" />}
      </button>

      {open && (
        <div className="ml-[18px] border-l border-ge-border pl-1.5">
          {item.children.map(c => (
            <NavLink
              key={c.path}
              to={c.path}
              className={({ isActive }) => 'nav-item' + (isActive ? ' active' : '')}
            >
              <c.icon className="text-[15px] flex-shrink-0" />
              <span className="text-[12px] truncate">{c.label}</span>
            </NavLink>
          ))}
        </div>
      )}
    </div>
  )
}

export default function Sidebar() {
  const { sidebarCollapsed, setSidebarCollapsed } = useApp()

  return (
    <aside
      className={`flex flex-col bg-ge-dark border-r border-ge-border flex-shrink-0 z-10 transition-all duration-250 ${
        sidebarCollapsed ? 'w-14' : 'w-[220px]'
      }`}
    >
      {/* Logo — the Trinity Touch image (public/trinity-touch-logo.png). The PNG already carries
          its OWN opaque white background, so no extra chip/background/padding is added around it
          (that was the source of the empty gap) — it sits flush in the 52px header area, sized to
          fill it neatly. object-contain preserves the original proportions (no stretch/crop).
          Rendered from the shared Sidebar, so the spacing is identical on every page. */}
      <div className={`flex items-center border-b border-ge-border min-h-[52px] ${sidebarCollapsed ? 'justify-center px-2' : 'px-4'}`}>
        <img
          src="/trinity-touch-logo.png"
          alt="Trinity Touch"
          className={`object-contain ${sidebarCollapsed ? 'h-8 w-10' : 'h-10 max-w-full'}`}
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
              {items.map(item =>
                item.children ? (
                  <NavGroup key={item.label} item={item} collapsed={sidebarCollapsed} />
                ) : (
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
                )
              )}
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
