import type { Metadata } from 'next'
import { DESCRIPTION, SITE_NAME, TITLE } from './content'

/* The public address, when the deployment names one (a build argument in deploy/docker/web.Dockerfile).
   Without it the canonical link and absolute image addresses are left out rather than guessed. */
const siteUrl = (process.env.NEXT_PUBLIC_SITE_URL ?? '').trim()

const image = { url: '/landing/social.png', width: 1200, height: 630, alt: 'Prospektor: a search area on a map, with a dot for each business found.' }

/** The landing page is the one v2 page search engines may index. */
export const landingMetadata: Metadata = {
  ...(siteUrl ? { metadataBase: new URL(siteUrl), alternates: { canonical: '/' } } : {}),
  title: { absolute: TITLE },
  description: DESCRIPTION,
  robots: { index: true, follow: true },
  openGraph: { title: TITLE, description: DESCRIPTION, siteName: SITE_NAME, type: 'website', locale: 'en', ...(siteUrl ? { url: '/', images: [image] } : {}) },
  twitter: { card: siteUrl ? 'summary_large_image' : 'summary', title: TITLE, description: DESCRIPTION, ...(siteUrl ? { images: [image] } : {}) },
}
