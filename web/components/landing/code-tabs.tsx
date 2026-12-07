import { CopyButton } from '@/components/osui/copy-button'
import { TerminalLogCard } from '@/components/osui/terminal-log'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/wensity/tabs'
import { cn } from '@/lib/utils'
import { COMMANDS, type Command } from './content'

/** One command per surface, in a tabbed terminal card with a copy button. */
export function CodeTabs({ commands = COMMANDS, label, className }: { commands?: readonly Command[]; label: string; className?: string }) {
  return (
    <Tabs variant="underline" defaultValue={commands[0]!.id} className={cn('lp-card min-w-0 overflow-hidden', className)}>
      <TabsList aria-label={label} className="flex w-full gap-1 overflow-x-auto px-3 no-scrollbar">
        {commands.map((command) => (
          <TabsTrigger key={command.id} value={command.id} className="h-11 px-3 font-mono text-xs uppercase tracking-[0.08em]">
            {command.label}
          </TabsTrigger>
        ))}
      </TabsList>
      {commands.map((command) => (
        <TabsContent key={command.id} value={command.id}>
          <TerminalLogCard
            title={command.title}
            prompt="$"
            lines={command.lines.map((text) => ({ type: text.startsWith(' ') ? 'out' : 'cmd', text }))}
            className="rounded-none border-0 bg-transparent"
            action={
              <CopyButton
                value={command.copy}
                aria-label={`Copy the ${command.label} command`}
                className="h-8 shrink-0 border-line bg-transparent px-2.5 text-xs text-ink-2 shadow-none hover:text-ink active:bg-transparent active:shadow-none"
              />
            }
          />
        </TabsContent>
      ))}
    </Tabs>
  )
}
