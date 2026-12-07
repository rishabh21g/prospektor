import { DocsLayout } from 'fumadocs-ui/layouts/docs'
import { Wordmark } from '@/components/shell/wordmark'
import { source } from '@/lib/docs/source'

const REPO_URL = 'https://github.com/rishabh21g/prospektor'

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <DocsLayout tree={source.getPageTree()} nav={{ title: <Wordmark className="text-lg" />, url: '/' }} githubUrl={REPO_URL}>
      {children}
    </DocsLayout>
  )
}
