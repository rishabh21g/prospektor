import { Closing } from './closing'
import { journey as journeyFor, type Release } from './content'
import { Crawl } from './crawl'
import { Deliver } from './deliver'
import { Developers } from './developers'
import { Discover } from './discover'
import { DocsList } from './docs-list'
import { Enrich } from './enrich'
import { Faq } from './faq'
import { Footer } from './footer'
import { Hero } from './hero'
import { Hosting } from './hosting'
import { How } from './how'
import { Keys } from './keys'
import { Nav } from './nav'
import { SourceTicker } from './source-ticker'
import { StepBar } from './step-bar'
import './landing.css'

interface LandingPageProps {
  release: Release
  /** Read from the API's /meta when it answers; the page never hardcodes the figure. */
  signupCredits?: number | null
}

export function LandingPage({ release, signupCredits = null }: LandingPageProps) {
  const journey = journeyFor(release, signupCredits)
  return (
    <div className="lp bg-pine">
      <Nav journey={journey} />
      <main id="main">
        <Hero />
        <SourceTicker />
        <How />
        {/* The step bar sticks only while these sections are on screen, and the nav stays pine above
            it: the wrapper comes first in document order, so useNavTheme reads it before its sections. */}
        <div data-nav-theme="dark">
          <StepBar />
          <Discover />
          <Crawl />
          <Enrich />
          <Deliver />
          <Keys />
          <Developers />
        </div>
        <Hosting journey={journey} />
        <Faq />
        <DocsList />
        <Closing />
      </main>
      <Footer journey={journey} />
    </div>
  )
}
