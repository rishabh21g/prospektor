/* next-themes' anti-flash script only has to run in the server HTML. When the provider mounts on the
   client, the same tag would make React warn that scripts never run there, so the client marks it
   as data; next-themes suppresses the hydration mismatch on that tag. */
export const themeScriptProps = { type: typeof window === 'undefined' ? undefined : 'application/json' }
