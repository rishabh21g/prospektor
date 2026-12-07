/**
 * Leaves the current document for `path` with a full load. Used when the session changes
 * (sign in, sign out, switch organisation), so the server renders with the new cookie and
 * nothing cached for the previous session survives.
 */
export function loadPage(path: string) {
  window.location.assign(path)
}
