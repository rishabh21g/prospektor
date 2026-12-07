import Link from 'next/link'
import { Wordmark } from '@/components/shell/wordmark'
import { SUPPORT_LINKS } from '@/components/support/support-links'
import { ATTRIBUTION_HREF } from '@/lib/sources'
import { DATA_LICENSES_HREF, DOCS_HREF, REPO_URL, SELF_HOST_HREF, type Journey } from './content'

interface FooterLink {
  label: string
  href: string
  external?: boolean
}

const link = 'rounded-sm text-cream/70 transition-colors duration-200 hover:text-cream'

function Column({ title, links }: { title: string; links: FooterLink[] }) {
  return (
    <div>
      <h2 className="eyebrow text-stone">{title}</h2>
      <ul className="mt-4 space-y-2.5 text-sm">
        {links.map((item) => (
          <li key={item.label}>
            <a href={item.href} className={link} {...(item.external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}>
              {item.label}
            </a>
          </li>
        ))}
      </ul>
    </div>
  )
}

export function Footer({ journey }: { journey: Journey }) {
  const navigation: FooterLink[] = [
    { label: 'How it works', href: '#how' },
    { label: 'Developers', href: '#developers' },
    { label: 'Questions', href: '#questions' },
    journey.signIn,
  ]
  const project: FooterLink[] = [
    { label: 'Docs', href: DOCS_HREF },
    { label: 'Self-hosting', href: SELF_HOST_HREF },
    { label: 'Data licences', href: DATA_LICENSES_HREF },
    { label: 'Data attribution', href: ATTRIBUTION_HREF },
  ]
  const community: FooterLink[] = [
    { label: 'GitHub', href: REPO_URL, external: true },
    { label: 'Issues', href: `${REPO_URL}/issues`, external: true },
    ...SUPPORT_LINKS.map((support) => ({ label: support.label, href: support.href, external: true })),
  ]
  return (
    <footer className="lp-tone-pine grain border-t border-cream/10 px-6 pb-10 pt-16 xl:px-10">
      <div className="lp-container">
        <div className="grid gap-12 md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <div className="max-w-[20rem]">
            <Link href="/" aria-label="Prospektor, home" className="inline-block rounded-sm">
              <Wordmark />
            </Link>
            <p className="mt-4 text-sm text-cream/70">Local business lists with a source for every value. Open source and self-hostable.</p>
          </div>
          <nav aria-label="Footer" className="grid grid-cols-2 gap-10 sm:grid-cols-3">
            <Column title="Navigation" links={navigation} />
            <Column title="Project" links={project} />
            <Column title="Community" links={community} />
          </nav>
        </div>
        <div className="mt-14 flex flex-col gap-2 border-t border-cream/10 pt-6 text-xs text-cream/60 md:flex-row md:justify-between">
          <p>Prospektor is free software under the AGPL-3.0 licence.</p>
          <p>Product names and logos belong to their owners; no affiliation is implied.</p>
        </div>
      </div>
    </footer>
  )
}
