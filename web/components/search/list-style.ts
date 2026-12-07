import { cn } from '@/lib/utils'

/* Rows in the list style: hairlines between them, and the row under the pointer or the keyboard
   framed by a 2px accent border (10px corners) over a faint accent tint. Cells carry the frame,
   so the table keeps its semantics. */
export const LIST_TABLE = '[&_table]:border-separate [&_table]:border-spacing-0'
/** A Wensity table without its own surface, for a list that sits in a card or on the page. */
export const LIST_BARE = 'rounded-none border-0 bg-transparent [box-shadow:none]'
export const LIST_ROW = 'group/row border-b-0 hover:bg-transparent'
export const CELL = cn(
  'border-b border-line transition-[background-color,box-shadow] duration-[var(--dur-move)]',
  'group-hover/row:border-transparent group-hover/row:bg-flag-wash group-focus-within/row:border-transparent group-focus-within/row:bg-flag-wash',
  'group-hover/row:shadow-[inset_0_2px_0_var(--flag),inset_0_-2px_0_var(--flag)] group-focus-within/row:shadow-[inset_0_2px_0_var(--flag),inset_0_-2px_0_var(--flag)]',
)
export const FIRST =
  'rounded-l-[10px] group-hover/row:shadow-[inset_2px_0_0_var(--flag),inset_0_2px_0_var(--flag),inset_0_-2px_0_var(--flag)] group-focus-within/row:shadow-[inset_2px_0_0_var(--flag),inset_0_2px_0_var(--flag),inset_0_-2px_0_var(--flag)]'
export const LAST =
  'rounded-r-[10px] group-hover/row:shadow-[inset_-2px_0_0_var(--flag),inset_0_2px_0_var(--flag),inset_0_-2px_0_var(--flag)] group-focus-within/row:shadow-[inset_-2px_0_0_var(--flag),inset_0_2px_0_var(--flag),inset_0_-2px_0_var(--flag)]'
