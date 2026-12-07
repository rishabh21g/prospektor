/* A template re-mounts on every navigation, so each dashboard page eases in. */
export default function ShellTemplate({ children }: { children: React.ReactNode }) {
  return <div className="page-in">{children}</div>
}
