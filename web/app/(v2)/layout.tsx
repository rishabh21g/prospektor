import type { Metadata, Viewport } from 'next'
import { Providers } from '@/components/shell/providers'
import { fontVariables } from './fonts'
import './globals.css'

export const metadata: Metadata = {
  title: { default: 'Prospektor', template: '%s · Prospektor' },
  description: 'Name a place and a trade. Get the list of local businesses, with where each detail came from.',
  applicationName: 'Prospektor',
  robots: { index: false },
}

/* Match --paper in each theme, for the browser chrome. */
export const viewport: Viewport = {
  colorScheme: 'light dark',
  themeColor: [
    { media: '(prefers-color-scheme: light)', color: '#f6f1e7' },
    { media: '(prefers-color-scheme: dark)', color: '#001c16' },
  ],
}

export default function V2RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={fontVariables} suppressHydrationWarning>
      <body className="antialiased">
        <a
          href="#main"
          className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-[200] focus:rounded-control focus:bg-ink focus:px-4 focus:py-2 focus:text-paper"
        >
          Skip to content
        </a>
        <Providers>{children}</Providers>
      </body>
    </html>
  )
}
