import { Plus } from '@phosphor-icons/react/dist/ssr'
import { Alert } from '@/components/wensity/alert'
import { Card } from '@/components/wensity/card'
import { EmptyState } from '@/components/wensity/empty-state'
import { cn } from '@/lib/utils'
import { LinkButton } from './link-button'
import { NEW_SEARCH_HREF } from './nav'

/** The dashboard's card surface, on Wensity's Card: raised paper, a 1px line, 12px corners. */
export const CARD = 'border border-line bg-paper-raised'

/** An empty state: Wensity's, in a calm card, its title as one sentence in display type and the one button that fills it. */
export function Empty({ says, description, action, footer, className }: { says: string; description?: string; action?: React.ReactNode; footer?: React.ReactNode; className?: string }) {
  return (
    <Card className={cn(CARD, 'max-w-[640px]', className)}>
      <EmptyState
        title={says}
        description={description}
        action={action}
        footer={footer}
        className="items-start gap-6 px-6 py-8 text-left sm:px-8 sm:py-10 [--primitive-font-display:var(--font-display)] [&>div]:items-start [&>div]:justify-start [&>div:last-child]:w-full [&>div>p:first-child]:text-2xl [&>div>p:first-child]:font-normal [&>div>p:first-child]:leading-[1.875rem] [&>div>p:first-child]:tracking-[-0.03em] [&>div>p:nth-child(2)]:max-w-none [&>div>p:nth-child(2)]:text-sm"
      />
    </Card>
  )
}

export function NewSearchButton() {
  return (
    <LinkButton href={NEW_SEARCH_HREF}>
      <Plus aria-hidden="true" weight="bold" />
      New search
    </LinkButton>
  )
}

/** A failed load, in place of the content: what failed, the request id, one way forward. */
export function LoadError({ message, requestId, action }: { message: string; requestId?: string | null; action?: React.ReactNode }) {
  return (
    <Alert
      variant="error"
      title={message}
      description={requestId ? <span className="font-mono text-xs">Request {requestId}</span> : undefined}
      action={action}
      className="max-w-[640px]"
    />
  )
}
