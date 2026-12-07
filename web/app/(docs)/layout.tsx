import type { Metadata, Viewport } from 'next'
import { RootProvider } from 'fumadocs-ui/provider/next'
import { fontVariables } from '../(v2)/fonts'
import './docs.css'

export const metadata: Metadata = {
  title: { default: 'Prospektor docs', template: '%s · Prospektor docs' },
  description: 'How to run Prospektor: the hosted app, self-hosting, the CLI, the MCP server and the HTTP API.',
  applicationName: 'Prospektor',
}

/* Match --paper in each theme, for the browser chrome. */
export const viewport: Viewport = {
  colorScheme: 'light dark',
  themeColor: [
    { media: '(prefers-color-scheme: light)', color: '#fdfcfb' },
    { media: '(prefers-color-scheme: dark)', color: '#0f0e0c' },
  ],
}

/* The docs site has its own root layout: Fumadocs brings its own providers and styles. */
export default function DocsRootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={fontVariables} suppressHydrationWarning>
      <body className="flex min-h-screen flex-col antialiased">
        <RootProvider theme={{ attribute: 'class', defaultTheme: 'light', enableSystem: true }} search={{ options: { api: '/docs-search' } }}>
          {children}
        </RootProvider>
      </body>
    </html>
  )
}
