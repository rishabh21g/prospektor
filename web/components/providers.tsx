'use client'

import { MotionConfig } from 'motion/react'
import { ThemeProvider } from 'next-themes'
import { themeScriptProps } from '@/lib/theme-script'
import { TooltipProvider } from '@/components/wensity/tooltip'

export function Providers({ children }: { children: React.ReactNode }) {
  return (
    <ThemeProvider attribute="class" defaultTheme="light" enableSystem={false} scriptProps={themeScriptProps}>
      <MotionConfig reducedMotion="user">
        <TooltipProvider delay={150}>{children}</TooltipProvider>
      </MotionConfig>
    </ThemeProvider>
  )
}
