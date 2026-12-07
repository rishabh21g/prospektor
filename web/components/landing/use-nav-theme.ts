'use client'

import { useEffect, useState } from 'react'

export type NavTheme = 'dark' | 'light'

/** The theme of the section under a line `lineY` pixels from the top, from sections tagged `data-nav-theme`.
    Read on scroll (once per frame), so an instant jump to an anchor lands on the right colour too. */
export function useNavTheme(lineY: number): NavTheme {
  const [theme, setTheme] = useState<NavTheme>('dark')

  useEffect(() => {
    let frame = 0
    const read = () => {
      frame = 0
      const sections = document.querySelectorAll<HTMLElement>('[data-nav-theme]')
      for (const section of sections) {
        const { top, bottom } = section.getBoundingClientRect()
        if (top <= lineY && bottom > lineY) {
          setTheme(section.dataset.navTheme === 'light' ? 'light' : 'dark')
          return
        }
      }
    }
    const schedule = () => {
      if (frame === 0) frame = requestAnimationFrame(read)
    }
    read()
    window.addEventListener('scroll', schedule, { passive: true })
    window.addEventListener('resize', schedule)
    return () => {
      window.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
      if (frame !== 0) cancelAnimationFrame(frame)
    }
  }, [lineY])

  return theme
}
