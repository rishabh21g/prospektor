import { AppShell } from '@/components/shell/app-shell'

/* Pages in this group sit inside the shell. /app/welcome goes beside the group, not in it:
   the first-run search has no sidebar (information-architecture §5). */
export default function ShellLayout({ children }: { children: React.ReactNode }) {
  return <AppShell>{children}</AppShell>
}
