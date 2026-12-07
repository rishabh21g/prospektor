import { cn } from '@/lib/utils'

/** The narrator's sentence that opens an auth screen, and an optional plain line under it. */
export function AuthHeading({ children, lead }: { children: React.ReactNode; lead?: React.ReactNode }) {
  return (
    <header className="space-y-2">
      <h1 className="say-lg text-ink">{children}</h1>
      {lead ? <p className="text-ink-2">{lead}</p> : null}
    </header>
  )
}

/** The text links under a form, separated from it by one rule. */
export function AuthLinks({ children, className }: { children: React.ReactNode; className?: string }) {
  return <div className={cn('flex flex-col gap-2 border-t border-line pt-6 text-ink-2', className)}>{children}</div>
}
