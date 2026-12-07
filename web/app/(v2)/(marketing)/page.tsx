import { LandingPage } from '@/components/landing/landing-page'
import { landingMetadata } from '@/components/landing/metadata'

export const metadata = landingMetadata

/* The landing page at `/`, static. Until the cut-over this file is what production serves:
   its buttons lead to the live v1 app. With PROSPEKTOR_WEB_V2=1 the proxy serves
   app/(v2)/v2/home instead, whose buttons lead to sign-up. At the cut-over this page
   takes that one's body and v2/home is deleted. */
export default function LandingV1Page() {
  return <LandingPage release="v1" />
}
