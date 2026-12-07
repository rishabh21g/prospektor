import Link from 'next/link'
import { Wordmark } from '@/components/shell/wordmark'
import { DATA_LICENSES_HREF } from './content'

interface Credit {
  name: string
  href: string
  /** What Prospektor uses it for. */
  use: string
  licence: { name: string; href: string }
  /** The credit in the publisher's words (`SourceSpec.licence.attribution`), or the map style's. */
  notice: string
  /** Where the publisher keeps its own notices. */
  more?: { label: string; href: string }
}

/* Keep in step with prospektor/sources/bulk/*.py (`licence`), docs/reference/data-licenses.md and public/map/style-*.json. */
const CREDITS: readonly Credit[] = [
  {
    name: 'Overture Maps Places',
    href: 'https://overturemaps.org',
    use: 'Business listings: name, category, address, and a website, phone or email where one is listed.',
    licence: { name: 'CDLA-Permissive-2.0, with some rows under Apache-2.0 or CC0-1.0', href: 'https://cdla.dev/permissive-2-0/' },
    notice: '© Overture Maps Foundation, overturemaps.org',
    more: { label: 'Notices of the sources Overture draws on', href: 'https://docs.overturemaps.org/attribution/' },
  },
  {
    name: 'Foursquare OS Places',
    href: 'https://opensource.foursquare.com/os-places/',
    use: 'Business listings: name, category, address, and a website, phone or email where one is listed.',
    licence: { name: 'Apache-2.0', href: 'https://www.apache.org/licenses/LICENSE-2.0' },
    notice: '© 2025 Foursquare Labs, Inc. All rights reserved. Foursquare OS Places, licensed under Apache-2.0.',
    more: { label: 'Foursquare’s NOTICE file', href: 'https://fsq-os-places-us-east-1.s3.amazonaws.com/NOTICE.txt' },
  },
  {
    name: 'All The Places',
    href: 'https://www.alltheplaces.xyz/',
    use: 'Locations of chains, as the chains publish them.',
    licence: { name: 'CC0-1.0', href: 'https://creativecommons.org/publicdomain/zero/1.0/' },
    notice: 'Chain location data from All The Places (alltheplaces.xyz), CC0. No credit is required; this one is given freely.',
  },
  {
    name: 'OpenStreetMap',
    href: 'https://www.openstreetmap.org',
    use: 'Turning the name of a region into a place on the map, and the suggestions shown while a region is typed (through Nominatim and Photon). No OpenStreetMap data is put into a list of businesses.',
    licence: { name: 'Open Database License (ODbL) 1.0', href: 'https://opendatacommons.org/licenses/odbl/1-0/' },
    notice: '© OpenStreetMap contributors',
    more: { label: 'openstreetmap.org/copyright', href: 'https://www.openstreetmap.org/copyright' },
  },
  {
    name: 'OpenFreeMap and OpenMapTiles',
    href: 'https://openfreemap.org',
    use: 'The map drawn behind a search and its results.',
    licence: { name: 'OpenMapTiles schema, CC BY 4.0; map data under the ODbL', href: 'https://openmaptiles.org/' },
    notice: 'OpenFreeMap © OpenMapTiles. Data from OpenStreetMap.',
    more: { label: 'openstreetmap.org/copyright', href: 'https://www.openstreetmap.org/copyright' },
  },
]

const link = 'rounded-sm underline decoration-line-control underline-offset-4 transition-colors duration-(--dur-quick) hover:decoration-ink'
const outside = { target: '_blank', rel: 'noreferrer' } as const

/** The credits the data licences ask for, in one plain page. Complete, and deliberately small. */
export function AttributionPage() {
  return (
    <div className="mx-auto w-full max-w-[80rem] px-4 pb-24 sm:px-6">
      <header className="flex h-[4.5rem] items-center">
        <Link href="/" aria-label="Prospektor, home" className="rounded-sm">
          <Wordmark />
        </Link>
      </header>
      <main id="main" className="max-w-[44rem] pt-10 text-sm leading-6 text-ink-2">
        <h1 className="font-serif text-[1.75rem] leading-9 text-ink">Data attribution</h1>
        <p className="mt-4">
          Prospektor builds each list from open data about places and from the public pages of each business’s own website. The open data is the work of the
          publishers below, used under the licences shown. A list may draw on any of them.
        </p>
        <ul className="mt-10 border-t border-line">
          {CREDITS.map((credit) => (
            <li key={credit.name} className="border-b border-line py-6">
              <h2 className="type-strong text-ink">
                <a href={credit.href} className={link} {...outside}>
                  {credit.name}
                </a>
              </h2>
              <p className="mt-1">{credit.use}</p>
              <p className="mt-3 text-ink">{credit.notice}</p>
              <p className="mt-1">
                Licence:{' '}
                <a href={credit.licence.href} className={link} {...outside}>
                  {credit.licence.name}
                </a>
                {credit.more ? (
                  <>
                    {' · '}
                    <a href={credit.more.href} className={link} {...outside}>
                      {credit.more.label}
                    </a>
                  </>
                ) : null}
              </p>
            </li>
          ))}
        </ul>
        <p className="mt-6">
          A value read from a business’s website is marked as such beside the value. Data fetched with an organisation’s own key for another provider is
          credited to that provider beside each value.
        </p>
        <p className="mt-4">
          Every source’s licence and what it asks for are in the{' '}
          <Link href={DATA_LICENSES_HREF} className={link}>
            data licences reference
          </Link>
          .
        </p>
      </main>
    </div>
  )
}
