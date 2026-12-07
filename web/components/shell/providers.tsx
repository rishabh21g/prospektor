'use client'

import { useState } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MotionConfig } from 'motion/react'
import { ThemeProvider } from 'next-themes'
import { themeScriptProps } from '@/lib/theme-script'
import { ToastList, ToastProvider } from '@/components/wensity/toast'
import { TooltipProvider } from '@/components/wensity/tooltip'
import { ApiError } from '@/lib/api-error'

function newQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        // One automatic retry for reads that failed on the server's side; never for a 4xx.
        retry: (failures, error) => failures < 1 && !(error instanceof ApiError && error.status < 500),
      },
      mutations: { retry: false },
    },
  })
}

/** Theme, motion preference, the query cache and the toast queue for every v2 page. */
export function Providers({ children }: { children: React.ReactNode }) {
  const [queryClient] = useState(newQueryClient)
  return (
    <ThemeProvider attribute="class" defaultTheme="light" enableSystem disableTransitionOnChange scriptProps={themeScriptProps}>
      <MotionConfig reducedMotion="user">
        <QueryClientProvider client={queryClient}>
          <TooltipProvider delay={150}>
            <ToastProvider>
              {children}
              {/* Bottom right; centred above the bottom bar on phones. */}
              <ToastList
                placement="bottom-right"
                className="max-sm:inset-x-4 max-sm:bottom-20 max-sm:right-auto max-sm:items-center"
              />
            </ToastProvider>
          </TooltipProvider>
        </QueryClientProvider>
      </MotionConfig>
    </ThemeProvider>
  )
}
