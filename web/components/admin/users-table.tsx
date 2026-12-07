'use client'

import { useState } from 'react'
import { MagnifyingGlass } from '@phosphor-icons/react'
import { RowsSkeleton } from '@/components/settings/section'
import { Refreshing } from '@/components/shell/pending'
import { Empty, LoadError } from '@/components/shell/states'
import { Button } from '@/components/wensity/button'
import { Input } from '@/components/wensity/input'
import { StatusPill, TABLE_CARD, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { useAdminUsers, useSetUserDisabled } from '@/lib/client/queries/admin'
import { useDebounced } from '@/lib/client/queries/search'
import { useSession } from '@/lib/client/queries/session'
import { day } from '@/lib/format'
import type { AdminUser } from '@/lib/types/api'
import { DisableDialog } from './disable-dialog'
import { problemOf } from './problem'
import { ResetLinkDialog } from './reset-link-dialog'
import { Refusal, ShowMore } from './said'
import { membershipWords, userState } from './words'

interface RowProps {
  user: AdminUser
  own: boolean
  enabling: boolean
  onReset: () => void
  onDisable: () => void
  onEnable: () => void
}

function UserRow({ user, own, enabling, onReset, onDisable, onEnable }: RowProps) {
  return (
    <TableRow>
      <TableCell>
        <span className="type-strong block break-all text-ink">{user.email}</span>
        {user.name ? <span className="block text-ink-2">{user.name}</span> : null}
      </TableCell>
      <TableCell>
        <StatusPill tone={user.disabled ? 'danger' : user.email_verified ? 'verified' : 'caution'}>{userState(user)}</StatusPill>
      </TableCell>
      <TableCell className="text-ink-2 max-md:hidden">{membershipWords(user)}</TableCell>
      <TableCell className="tabular font-mono text-[0.75rem] text-ink-2 max-sm:hidden">{day(user.last_login_at) || 'Never'}</TableCell>
      <TableCell>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" size="sm" disabled={user.disabled} onClick={onReset}>Reset link</Button>
          {user.disabled ? (
            <Button variant="outline" size="sm" loading={enabling} onClick={onEnable}>Enable</Button>
          ) : (
            // The API refuses this for the admin's own account; the button says so before they try.
            <Button variant="outline" size="sm" disabled={own} title={own ? 'You cannot disable your own account.' : undefined} onClick={onDisable}>
              Disable
            </Button>
          )}
        </div>
      </TableCell>
    </TableRow>
  )
}

/** Every user of the deployment: find by email, disable or enable, hand out a reset link. */
export function UsersTable() {
  const me = useSession().user.id
  const [text, setText] = useState('')
  const q = useDebounced(text.trim(), 300)
  const users = useAdminUsers(q)
  // From the first keystroke until the answer for what is typed now.
  const finding = users.isPlaceholderData || text.trim() !== q
  const enable = useSetUserDisabled()
  const [resetFor, setResetFor] = useState<AdminUser | null>(null)
  const [disabling, setDisabling] = useState<AdminUser | null>(null)
  const rows = users.data?.pages.flatMap((page) => page.data) ?? []

  return (
    <div className="space-y-4">
      <Input
        type="search"
        aria-label="Find a user by email"
        placeholder="Find by email"
        leftIcon={<MagnifyingGlass aria-hidden="true" className="size-4" />}
        value={text}
        onChange={(event) => setText(event.target.value)}
        containerClassName="max-w-sm"
      />
      <Refusal problem={enable.error ? problemOf(enable.error) : null} />
      {users.isPending ? (
        <RowsSkeleton label="Loading users" />
      ) : users.isError && rows.length === 0 ? (
        <LoadError {...problemOf(users.error)} action={<Button variant="outline" onClick={() => void users.refetch()}>Try again</Button>} />
      ) : rows.length === 0 ? (
        <Empty says={text.trim() ? 'No user has an email like that.' : 'Nobody has signed up yet.'} />
      ) : (
        <Refreshing active={finding}>
          <Table density="comfortable" className={TABLE_CARD}>
            <TableHeader>
              <TableRow>
                <TableHead>User</TableHead>
                <TableHead>State</TableHead>
                <TableHead className="max-md:hidden">Organisations</TableHead>
                <TableHead className="max-sm:hidden">Last sign-in</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((user) => (
                <UserRow
                  key={user.id}
                  user={user}
                  own={user.id === me}
                  enabling={enable.isPending && enable.variables?.id === user.id}
                  onReset={() => setResetFor(user)}
                  onDisable={() => setDisabling(user)}
                  onEnable={() => enable.mutate({ id: user.id, disabled: false })}
                />
              ))}
            </TableBody>
          </Table>
        </Refreshing>
      )}
      <ShowMore more={users.hasNextPage} loading={users.isFetchingNextPage} failed={users.isFetchNextPageError} onMore={() => void users.fetchNextPage()} noun="users" />
      <ResetLinkDialog user={resetFor} onClose={() => setResetFor(null)} />
      <DisableDialog user={disabling} onClose={() => setDisabling(null)} />
    </div>
  )
}
