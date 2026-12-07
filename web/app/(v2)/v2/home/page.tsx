import { LandingPage } from '@/components/landing/landing-page'
import { landingMetadata } from '@/components/landing/metadata'
import { apiInternalUrl } from '@/lib/config'

export const metadata = landingMetadata

/* Static, refreshed hourly so the starting-credits figure follows the API. */
export const revalidate = 3600

/** A new organisation's starting credits, from GET /meta; null when the API does not answer. */
async function signupCredits(): Promise<number | null> {
  try {
    const response = await fetch(`${apiInternalUrl()}/api/v2/meta`, { headers: { Accept: 'application/json' }, next: { revalidate }, signal: AbortSignal.timeout(2000) })
    if (!response.ok) return null
    const meta = (await response.json()) as { signup_credits?: unknown }
    return typeof meta.signup_credits === 'number' && meta.signup_credits > 0 ? meta.signup_credits : null
  } catch {
    return null
  }
}

/* The landing page served at `/` when PROSPEKTOR_WEB_V2=1 (proxy.ts): accounts and sign-up. */
export default async function LandingV2Page() {
  return <LandingPage release="v2" signupCredits={await signupCredits()} />
}
