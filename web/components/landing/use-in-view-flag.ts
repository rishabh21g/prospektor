'use client'

import { useEffect, useRef, useState } from 'react'

/** Whether the element is on screen now (`once: false`) or has ever been (`once: true`). */
export function useInViewFlag<T extends Element>({ once, rootMargin = '0px' }: { once: boolean; rootMargin?: string }) {
  const ref = useRef<T>(null)
  const [inView, setInView] = useState(false)

  useEffect(() => {
    const element = ref.current
    if (!element) return
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry) return
        setInView(entry.isIntersecting)
        if (once && entry.isIntersecting) observer.disconnect()
      },
      { rootMargin },
    )
    observer.observe(element)
    return () => observer.disconnect()
  }, [once, rootMargin])

  return [ref, inView] as const
}
