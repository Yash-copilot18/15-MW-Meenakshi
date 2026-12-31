// src/components/Header/Header.jsx
import React from 'react'
import { MdLightMode, MdDarkMode } from 'react-icons/md'
import { useApp } from '../../utils/AppContext'
import { SITE_NAME, SITE_LOCATION } from '../../utils/site'

export default function Header() {
  const { theme, toggleTheme } = useApp()

  // On the shell tokens, with the sidebar - so the chrome reads as one band
  // across the top and down the side. The shell follows light/dark, which is
  // what the client's reference does; this component only names the tokens.
  return (
    <header className="h-[52px] bg-ge-shell border-b border-ge-shellborder flex items-center pl-4 pr-3 gap-3 flex-shrink-0">
      {/* Title */}
      <div className="flex-1 min-w-0">
        <h1 className="text-[13px] font-semibold text-ge-shelltext leading-tight">
          {SITE_NAME}
        </h1>
        <p className="text-[10px] text-ge-shellmuted leading-tight truncate">
          {SITE_LOCATION}
        </p>
      </div>

      {/* Actions */}
      <div className="flex items-center gap-2">
        {/* Theme toggle */}
        <button
          onClick={toggleTheme}
          className="w-8 h-8 bg-ge-shell2 border border-ge-shellborder rounded-md flex items-center
                     justify-center text-ge-shellmuted hover:text-ge-shelltext transition-all"
          title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        >
          {theme === 'dark'
            ? <MdLightMode className="text-base" />
            : <MdDarkMode className="text-base" />
          }
        </button>

        {/* Trinity Touch - the owner's mark, hard against the right edge of the
            window. Same h-9 as the ACE logo in the Sidebar, so the two sit at the
            same size at either end of the top band; see the note there for why ACE
            uses a trimmed copy of its file to make that true. The PNG carries its
            own white background, so it sits flush with no chip or padding. */}
        <img
          src="/trinity-touch-logo.png"
          alt="Trinity Touch"
          className="h-9 object-contain"
        />
      </div>
    </header>
  )
}
