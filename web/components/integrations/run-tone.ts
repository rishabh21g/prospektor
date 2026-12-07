import type { Tone } from '@/components/settings/look'
import type { ItemStatus, RunStatus } from '@/lib/types/integrations'

/** The pill colour for a send's state; the words always say it too. */
export const RUN_TONE: Record<RunStatus, Tone> = {
  queued: 'neutral',
  running: 'flag',
  paused: 'caution',
  succeeded: 'verified',
  partial: 'caution',
  failed: 'danger',
  cancelled: 'neutral',
}

export const ITEM_TONE: Partial<Record<ItemStatus, Tone>> = { failed: 'danger', unknown: 'caution', created: 'verified', updated: 'verified' }
