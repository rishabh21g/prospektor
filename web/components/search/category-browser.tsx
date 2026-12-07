'use client'

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Check } from '@phosphor-icons/react'
import { Button } from '@/components/wensity/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogScrollBody, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { categoryTree } from '@/lib/client/resources'
import { useOrgId } from '@/lib/client/queries/search'
import { cn } from '@/lib/utils'

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  chosen: string[]
  onPick: (id: string) => void
}

const useTree = (orgId: string | null, parent: string | null, enabled: boolean) =>
  useQuery({
    queryKey: ['category-tree', orgId, parent],
    queryFn: ({ signal }) => categoryTree(parent, signal).then((page) => page.data),
    enabled,
    staleTime: 10 * 60_000,
  })

const ROW = 'flex min-h-9 w-full cursor-pointer items-center justify-between gap-2 rounded-control px-2.5 py-1.5 text-left outline-1 outline-transparent [outline-style:solid] transition-[outline-color,color] duration-[var(--dur-move)] hover:outline-flag max-sm:min-h-11'

/** For people who do not know the word: groups on the left, the categories in one on the right. */
export function CategoryBrowser({ open, onOpenChange, chosen, onPick }: Props) {
  const orgId = useOrgId()
  const [group, setGroup] = useState<string | null>(null)
  // The categories opened below the group, outermost first: the list is up to five levels deep.
  const [trail, setTrail] = useState<{ id: string; label: string }[]>([])
  const [filter, setFilter] = useState('')
  const groups = useTree(orgId, null, open)
  const active = group ?? groups.data?.[0]?.id ?? null
  const parent = trail.length ? trail[trail.length - 1].id : active
  const children = useTree(orgId, parent, open && parent !== null)
  const needle = filter.trim().toLowerCase()
  const shown = (children.data ?? []).filter((item) => !needle || item.label.toLowerCase().includes(needle) || item.aliases.some((alias) => alias.includes(needle)))

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent variant="scrollable" className="max-w-[640px]">
        <DialogHeader>
          <DialogTitle>All categories</DialogTitle>
          <DialogDescription>Pick a group, then the kind of business. Some kinds have more specific ones inside.</DialogDescription>
        </DialogHeader>
        <DialogScrollBody className="grid gap-4 sm:grid-cols-[200px_1fr]">
          <nav aria-label="Groups">
            <ul className="max-sm:flex max-sm:flex-wrap max-sm:gap-1">
              {(groups.data ?? []).map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    aria-current={item.id === active ? 'true' : undefined}
                    onClick={() => {
                      setGroup(item.id)
                      setTrail([])
                      setFilter('')
                    }}
                    className={cn(ROW, item.id === active ? 'type-strong bg-paper-sunk text-ink' : 'text-ink-2')}
                  >
                    {item.label}
                    <span className="font-mono text-xs tabular text-ink-3 max-sm:hidden">{item.child_count}</span>
                  </button>
                </li>
              ))}
            </ul>
          </nav>
          <div className="min-w-0 space-y-2">
            <Input aria-label="Filter this group" placeholder="Filter this group" value={filter} onChange={(event) => setFilter(event.target.value)} />
            {trail.length ? (
              <Button type="button" variant="link" size="sm" onClick={() => { setTrail(trail.slice(0, -1)); setFilter('') }} leftIcon={<ArrowLeft aria-hidden="true" />} className="min-h-9 px-0 text-ink-2 underline decoration-line-strong underline-offset-2 hover:text-ink">
                Back from {trail[trail.length - 1].label}
              </Button>
            ) : null}
            <ul aria-label="Categories" className="min-h-48">
              {shown.map((item) => {
                const picked = chosen.includes(item.id)
                return (
                  <li key={item.id} className="flex items-center gap-1">
                    <button
                      type="button"
                      disabled={picked}
                      onClick={() => {
                        onPick(item.id)
                        onOpenChange(false)
                      }}
                      className={cn(ROW, 'text-ink disabled:cursor-default disabled:text-ink-3')}
                    >
                      {item.label}
                      {picked ? <Check aria-label="Already chosen" className="size-4 text-verified" weight="bold" /> : null}
                    </button>
                    {item.child_count > 0 ? (
                      <button
                        type="button"
                        onClick={() => { setTrail([...trail, { id: item.id, label: item.label }]); setFilter('') }}
                        aria-label={`${item.child_count} more specific kinds of ${item.label}`}
                        className="min-h-9 shrink-0 cursor-pointer rounded-full border border-line px-2.5 font-mono text-xs tabular text-ink-2 transition-colors duration-[var(--dur-move)] hover:border-flag hover:text-ink max-sm:min-h-11"
                      >
                        {item.child_count} inside
                      </button>
                    ) : null}
                  </li>
                )
              })}
              {children.isSuccess && shown.length === 0 ? <li className="px-2.5 py-2 text-ink-2">Nothing in this group matches.</li> : null}
              {groups.isError || children.isError ? <li className="px-2.5 py-2 text-danger">The categories could not be loaded. Close this and try again.</li> : null}
            </ul>
          </div>
        </DialogScrollBody>
      </DialogContent>
    </Dialog>
  )
}
