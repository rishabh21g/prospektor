import type { ReactNode } from 'react'
import { BlurFade } from '@/components/ui/blur-fade'

/** Magic UI's blur fade at the page's one setting: 8px rise, 300ms, once, when it comes into view. */
export function Reveal({ children, delay = 0, className }: { children: ReactNode; delay?: number; className?: string }) {
  return (
    <BlurFade inView direction="up" offset={8} duration={0.3} blur="4px" delay={delay} inViewMargin="0px 0px -10% 0px" className={className}>
      {children}
    </BlurFade>
  )
}
