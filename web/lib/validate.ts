/* The trivial rules the client mirrors so a person hears about them before submitting.
   The server is the authority (docs/07-api/auth.md §5). */

export const PASSWORD_MIN = 10
export const PASSWORD_MAX = 128

export function emailProblem(value: string): string | null {
  const email = value.trim()
  if (!email) return 'Enter your email address.'
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return 'That does not look like an email address.'
  return null
}

/** Length is counted after NFKC normalisation, as the server counts it. */
export function newPasswordProblem(value: string): string | null {
  const length = [...value.normalize('NFKC')].length
  if (length === 0) return 'Choose a password.'
  if (length < PASSWORD_MIN) return `That password is too short. Use at least ${PASSWORD_MIN} characters.`
  if (length > PASSWORD_MAX) return `That password is too long. Use at most ${PASSWORD_MAX} characters.`
  return null
}
