'use client'

import { useState } from 'react'
import { MagnifyingGlass } from '@phosphor-icons/react'
import { RowsSkeleton } from '@/components/settings/section'
import { Refreshing } from '@/components/shell/pending'
import { Empty, LoadError } from '@/components/shell/states'
import { Button } from '@/components/wensity/button'
import { Input } from '@/components/wensity/input'
import { TABLE_CARD, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { useAdminOrgs } from '@/lib/client/queries/admin'
import { useDebounced } from '@/lib/client/queries/search'
import { count, day } from '@/lib/format'
import type { AdminOrg } from '@/lib/types/api'
import { GrantDialog } from './grant-dialog'
import { problemOf } from './problem'
import { ShowMore } from './said'

function OrgRow({ org, onGrant }: { org: AdminOrg; onGrant: () => void }) {
  return (
    <TableRow>
      <TableCell>
        <span className="type-strong block text-ink">{org.name}</span>
        <span className="block break-all font-mono text-[11px] text-ink-3">{org.id}</span>
      </TableCell>
      <TableCell className="tabular text-right font-mono text-[0.75rem]">{count(org.balance)}</TableCell>
      <TableCell className="tabular text-right font-mono text-[0.75rem] text-ink-2 max-sm:hidden">{count(org.reserved)}</TableCell>
      <TableCell className="tabular text-right font-mono text-[0.75rem] text-ink-2 max-md:hidden">{count(org.members)}</TableCell>
      <TableCell className="tabular text-right font-mono text-[0.75rem] text-ink-2 max-md:hidden">{count(org.searches)}</TableCell>
      <TableCell className="tabular font-mono text-[0.75rem] text-ink-2 max-sm:hidden">{day(org.created_at)}</TableCell>
      <TableCell className="text-right">
        <Button variant="outline" size="sm" onClick={onGrant}>Grant credits</Button>
      </TableCell>
    </TableRow>
  )
}

/** Every organisation of the deployment, with what it holds, and the grant. */
export function OrgsTable() {
  const [text, setText] = useState('')
  const q = useDebounced(text.trim(), 300)
  const orgs = useAdminOrgs(q)
  // From the first keystroke until the answer for what is typed now.
  const finding = orgs.isPlaceholderData || text.trim() !== q
  const [granting, setGranting] = useState<AdminOrg | null>(null)
  const rows = orgs.data?.pages.flatMap((page) => page.data) ?? []

  return (
    <div className="space-y-4">
      <Input
        type="search"
        aria-label="Find an organisation by name or id"
        placeholder="Find by name or id"
        leftIcon={<MagnifyingGlass aria-hidden="true" className="size-4" />}
        value={text}
        onChange={(event) => setText(event.target.value)}
        containerClassName="max-w-sm"
      />
      {orgs.isPending ? (
        <RowsSkeleton label="Loading organisations" />
      ) : orgs.isError && rows.length === 0 ? (
        <LoadError {...problemOf(orgs.error)} action={<Button variant="outline" onClick={() => void orgs.refetch()}>Try again</Button>} />
      ) : rows.length === 0 ? (
        <Empty says={text.trim() ? 'No organisation has a name or id like that.' : 'There are no organisations yet.'} />
      ) : (
        <Refreshing active={finding}>
          <Table density="comfortable" className={TABLE_CARD}>
            <TableHeader>
              <TableRow>
                <TableHead>Organisation</TableHead>
                <TableHead className="text-right">Credits</TableHead>
                <TableHead className="text-right max-sm:hidden">Reserved</TableHead>
                <TableHead className="text-right max-md:hidden">Members</TableHead>
                <TableHead className="text-right max-md:hidden">Searches</TableHead>
                <TableHead className="max-sm:hidden">Created</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((org) => (
                <OrgRow key={org.id} org={org} onGrant={() => setGranting(org)} />
              ))}
            </TableBody>
          </Table>
        </Refreshing>
      )}
      <ShowMore more={orgs.hasNextPage} loading={orgs.isFetchingNextPage} failed={orgs.isFetchNextPageError} onMore={() => void orgs.fetchNextPage()} noun="organisations" />
      <GrantDialog org={granting} onClose={() => setGranting(null)} />
    </div>
  )
}
