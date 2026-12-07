/* When a list on screen is not the answer to what was just asked. Pure, so every screen agrees. */

/** The parts of a TanStack query result these answers are read from. */
export interface ListState {
  isPlaceholderData: boolean
  isRefetching?: boolean
  isFetchingNextPage?: boolean
}

/**
 * True while the rows shown belong to the previous filter, sort or text. With `refetches`, a
 * re-read of the same rows counts too (after a change made on this screen); loading a further
 * page never does, since its button says so itself.
 */
export function isRefreshing(list: ListState, options: { refetches?: boolean } = {}): boolean {
  if (list.isPlaceholderData) return true
  return Boolean(options.refetches && list.isRefetching && !list.isFetchingNextPage)
}

/** The count line of a list: never a number that belongs to the previous question. */
export function countLine(state: { updating: boolean; counting: boolean; total: number | null }, words: (total: number) => string): string {
  if (state.updating) return 'Updating…'
  if (state.total !== null) return words(state.total)
  return state.counting ? 'Counting…' : ''
}
