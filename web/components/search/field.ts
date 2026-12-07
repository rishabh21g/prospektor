import { cn } from '@/lib/utils'

/** A search field's frame: the control line on raised paper, the accent while it has focus. An error keeps Wensity's own colour. */
export const fieldFrame = (error?: string) =>
  cn(
    'bg-paper-raised transition-[border-color,box-shadow] duration-[var(--dur-move)]',
    !error && 'border-line-control hover:border-ink focus-within:border-flag focus-within:shadow-[0_0_0_1px_var(--flag)] data-[popup-open]:border-flag',
  )
