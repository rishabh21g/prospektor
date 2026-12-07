import { ArrowRight } from '@phosphor-icons/react/dist/ssr'
import { CodeTabs } from './code-tabs'
import { COMMANDS, DEVELOPERS, DOCS_HREF } from './content'
import { Feature } from './feature'

const SURFACES = COMMANDS.filter((command) => command.id !== 'docker')

export function Developers() {
  return (
    <Feature
      copy={DEVELOPERS}
      tone="sheet"
      extra={
        <a href={DOCS_HREF} className="mt-8 inline-flex items-center gap-2 rounded-sm text-sm font-medium text-ink underline decoration-line-control underline-offset-4 transition-colors duration-200 hover:decoration-ink">
          Read the docs
          <ArrowRight aria-hidden="true" className="size-4" />
        </a>
      }
    >
      <CodeTabs commands={SURFACES} label="Ways to run a search" />
    </Feature>
  )
}
