// src/components/Header/Header.jsx
import React from 'react'
import { MdLightMode, MdDarkMode } from 'react-icons/md'
import { useApp } from '../../utils/AppContext'
import { SITE_NAME, SITE_LOCATION } from '../../utils/site'

export default function Header() {
  const { theme, toggleTheme } = useApp()

  return (
    <header className="h-[52px] bg-ge-dark border-b border-ge-border flex items-center px-4 gap-3 flex-shrink-0">
      {/* Title */}
      <div className="flex-1 min-w-0">
        <h1 className="text-[13px] font-semibold text-ge-text1 leading-tight">
          {SITE_NAME}
        </h1>
        <p className="text-[10px] text-ge-text3 leading-tight truncate">
          {SITE_LOCATION}
        </p>
      </div>

      {/* Actions */}
      <div className="flex items-center gap-2">
        {/* Theme toggle */}
        <button
          onClick={toggleTheme}
          className="w-8 h-8 bg-ge-surface border border-ge-border rounded-md flex items-center
                     justify-center text-ge-text2 hover:bg-ge-elevated hover:text-ge-text1 transition-all"
          title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        >
          {theme === 'dark'
            ? <MdLightMode className="text-base" />
            : <MdDarkMode className="text-base" />
          }
        </button>

        {/* Trinity Touch - the owner's mark, top right. The PNG carries its own
            white background, so it sits flush with no chip or padding around it. */}
        <img
          src="/trinity-touch-logo.png"
          alt="Trinity Touch"
          className="h-8 object-contain"
        />
      </div>
    </header>
  )
}
