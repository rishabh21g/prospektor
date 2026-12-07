import { Button } from '@/components/wensity/button'
import type { Problem } from './problem'

/** A refusal, said where the person is looking, with the request id for support. */
export function Refusal({ problem }: { problem: Problem | null }) {
  if (!problem) return null
  return (
    <p role="alert" className="text-danger">
      {problem.message}
      {problem.requestId ? <span className="type-hint block text-ink-3">Request {problem.requestId}</span> : null}
    </p>
  )
}

/** "Show more" under a cursor-paged table, and what to say when the next page fails. */
export function ShowMore({ more, loading, failed, onMore, noun }: { more: boolean; loading: boolean; failed: boolean; onMore: () => void; noun: string }) {
  if (!more && !failed) return null
  return (
    <div className="space-y-2">
      {more ? (
        <Button variant="outline" size="sm" loading={loading} onClick={onMore} className="rounded-full">
          {loading ? `Loading more ${noun}` : `Show more ${noun}`}
        </Button>
      ) : null}
      {failed ? <p role="alert" className="text-ink-2">More {noun} could not be loaded. Try again.</p> : null}
    </div>
  )
}
