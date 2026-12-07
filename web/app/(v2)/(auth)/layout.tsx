import Link from 'next/link'
import { PILLS } from '@/components/settings/look'
import { Wordmark } from '@/components/shell/wordmark'

/* Two halves on wide screens: a pine panel that says what the product does, with a flame-to-coral
   glow rising from its foot, and the form on the sheet. On a phone the panel shrinks to a pine band
   above the form. The panel takes the dark tokens, so the wordmark and the type on it turn cream. */
export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="grid min-h-dvh grid-rows-[auto_1fr] bg-paper lg:grid-cols-2 lg:grid-rows-1">
      <div className="dark grain relative isolate flex flex-col gap-16 overflow-hidden bg-pine px-4 py-5 text-ink sm:px-6 lg:sticky lg:top-0 lg:h-dvh lg:border-r lg:border-line lg:px-12 lg:py-12">
        <div
          aria-hidden="true"
          className="absolute inset-x-0 bottom-0 -z-10 h-[65%] bg-[radial-gradient(140%_90%_at_35%_105%,var(--flame)_0%,color-mix(in_oklab,var(--flame)_80%,var(--coral))_25%,color-mix(in_oklab,var(--coral)_45%,transparent)_50%,transparent_78%)] max-lg:hidden"
        />
        <div aria-hidden="true" className="absolute inset-x-0 bottom-0 -z-10 h-[65%] bg-[linear-gradient(to_bottom,var(--pine),transparent_40%)] max-lg:hidden" />
        <Link href="/" aria-label="Prospektor, home" className="inline-flex w-fit rounded-sm">
          <Wordmark />
        </Link>
        <div className="max-w-[34rem] space-y-6 max-lg:hidden">
          <p className="font-display text-[3rem] leading-[3.25rem] tracking-[-0.03em] text-balance text-ink">
            Every local business, with the <span className="accent-word">source</span> of each number.
          </p>
          <p className="eyebrow text-ink-2">Website · phone · email · provenance</p>
        </div>
      </div>
      <div className="flex justify-center px-4 sm:px-6 lg:items-center">
        <div className={`w-full max-w-[400px] pb-24 pt-10 max-sm:[--primitive-control-height-md:2.75rem] sm:pt-16 lg:py-16 ${PILLS}`}>
          <main id="main" className="space-y-8">
            {children}
          </main>
          <noscript>
            <p className="mt-8 text-ink-2">This form needs JavaScript to submit.</p>
          </noscript>
        </div>
      </div>
    </div>
  )
}
