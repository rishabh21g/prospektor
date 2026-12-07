'use client'

import { useState } from 'react'
import { CopyButton } from '@/components/osui/copy-button'
import { Refreshing } from '@/components/shell/pending'
import { Button } from '@/components/wensity/button'
import { Input } from '@/components/wensity/input'
import { Select } from '@/components/wensity/select'
import { StatusPill, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { ApiError } from '@/lib/api-error'
import { loadPage } from '@/lib/client/navigate'
import { useMeta, useSession } from '@/lib/client/queries/session'
import {
  flatMembers,
  useCancelInvitation,
  useChangeRole,
  useInvitations,
  useInvite,
  useLeaveOrg,
  useMembers,
  useRemoveMember,
} from '@/lib/client/queries/settings'
import { day } from '@/lib/format'
import { atLeast, canManage, grantableRoles, looksLikeEmail, needsPassword, reasonWords, ROLE_WORDS, splitValues } from '@/lib/settings'
import type { Role } from '@/lib/types/api'
import type { Invitation, Member } from '@/lib/types/settings'
import { Confirm } from './confirm'
import { AdminsOnly, Group, Problem, QueryError, RowsSkeleton, SettingsPage, useActionFailed } from './section'

const roleOptions = (roles: Role[]) => roles.map((role) => ({ value: role, label: ROLE_WORDS[role].label }))

interface Outcome {
  email: string
  /** Shown once, and only when email is not set up: the link is never stored. */
  link?: string
  problem?: string
}

function inviteProblem(error: unknown): string {
  if (error instanceof ApiError && error.code === 'conflict') return 'Already a member.'
  if (error instanceof ApiError && error.fields.email) return 'Not a valid email address.'
  return reasonWords(error)
}

function InviteGroup({ viewer }: { viewer: Role }) {
  const meta = useMeta()
  const invite = useInvite()
  const [text, setText] = useState('')
  const [role, setRole] = useState<Role>('member')
  const [outcomes, setOutcomes] = useState<Outcome[]>([])
  const [busy, setBusy] = useState(false)
  const [touched, setTouched] = useState(false)
  const emails = splitValues(text)
  const invalid = emails.filter((email) => !looksLikeEmail(email))
  const byHand = meta.email_mode !== 'smtp'

  async function send() {
    setBusy(true)
    // One call per address, sent together; each answers for itself.
    const results = await Promise.allSettled(emails.map((email) => invite.mutateAsync({ email, role })))
    const next = results.map<Outcome>((result, index) =>
      result.status === 'fulfilled' ? { email: emails[index], link: byHand ? result.value.accept_url : undefined } : { email: emails[index], problem: inviteProblem(result.reason) },
    )
    setOutcomes(next)
    setText(next.filter((outcome) => outcome.problem).map((outcome) => outcome.email).join(', '))
    setBusy(false)
  }

  return (
    <Group title="Invite people">
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault()
          if (emails.length > 0 && invalid.length === 0 && !busy) void send()
        }}
      >
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
          <Input
            label="Email addresses"
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder="sam@harbourline.example, alex@harbourline.example"
            autoComplete="off"
            spellCheck={false}
            hint="Several addresses can be separated by commas."
            onBlur={() => setTouched(true)}
            error={touched && invalid.length > 0 ? `Not an email address: ${invalid.join(', ')}` : undefined}
            containerClassName="flex-1"
          />
          <Select label="Role" aria-label="Role" options={roleOptions(grantableRoles(viewer))} value={role} onValueChange={(value) => setRole(value as Role)} fullWidth={false} triggerClassName="sm:w-40" />
        </div>
        <p className="type-hint text-ink-2">{ROLE_WORDS[role].description}</p>
        <Button type="submit" disabled={emails.length === 0 || invalid.length > 0} loading={busy}>
          {emails.length > 1 ? `Invite ${emails.length} people` : 'Invite'}
        </Button>
      </form>
      {outcomes.length > 0 ? (
        <ul className="space-y-3" aria-label="Invitations just sent">
          {outcomes.map((outcome) => (
            <li key={outcome.email} className="space-y-1.5">
              {outcome.problem ? (
                <Problem>
                  {outcome.email}: {outcome.problem}
                </Problem>
              ) : outcome.link ? (
                <>
                  <p className="text-ink">Email is not set up, so send this link to {outcome.email} yourself.</p>
                  <div className="flex items-center gap-2">
                    <code className="type-hint min-w-0 flex-1 truncate rounded-control border border-line bg-paper-sunk px-2 py-1.5 font-mono text-ink">{outcome.link}</code>
                    <CopyButton value={outcome.link} label="Copy link" className="h-8" />
                  </div>
                </>
              ) : (
                <p role="status" className="text-ink-2">
                  Invitation sent to {outcome.email}.
                </p>
              )}
            </li>
          ))}
        </ul>
      ) : null}
    </Group>
  )
}

type Pending = { kind: 'transfer'; member: Member } | { kind: 'remove'; member: Member } | { kind: 'leave' } | null

function MembersGroup({ members, viewer, selfId }: { members: Member[]; viewer: Role | null; selfId: string }) {
  const change = useChangeRole()
  const remove = useRemoveMember()
  const leave = useLeaveOrg()
  const failed = useActionFailed()
  const [pending, setPending] = useState<Pending>(null)
  const [askPassword, setAskPassword] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  function open(next: Pending) {
    setProblem(null)
    setAskPassword(false)
    setPending(next)
  }

  /** Two calls by the owner: grant `owner` to the other member, then lower their own role. */
  async function transfer(member: Member, password: string) {
    setBusy(true)
    setProblem(null)
    try {
      await change.mutateAsync({ userId: member.user_id, role: 'owner', password: password || undefined })
    } catch (error) {
      setBusy(false)
      if (needsPassword(error)) {
        setAskPassword(true)
        setProblem(error instanceof ApiError && error.code === 'invalid_credentials' ? 'That is not your password.' : 'Enter your password to transfer ownership.')
      } else setProblem(reasonWords(error))
      return
    }
    try {
      await change.mutateAsync({ userId: selfId, role: 'admin', password: password || undefined })
      setPending(null)
    } catch (error) {
      setProblem(`${member.name || member.email} is now an owner, but your own role was not changed. ${reasonWords(error)}`)
    }
    setBusy(false)
  }

  function onRole(member: Member, role: Role) {
    if (role === member.role) return
    if (role === 'owner') return open({ kind: 'transfer', member })
    change.mutate({ userId: member.user_id, role }, { onError: (error) => failed('The role was not changed.', error) })
  }

  const leaveProblem = (error: unknown) =>
    error instanceof ApiError && error.code === 'last_owner' ? 'You are the only owner. Transfer ownership to someone else before leaving.' : reasonWords(error)

  return (
    <Group title="Members">
      {/* A role is saved as soon as it is chosen: the table says so while it is. */}
      <Refreshing active={change.isPending} label="Saving the role">
        <Table density="comfortable">
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead>Role</TableHead>
              <TableHead className="max-sm:hidden">Last sign-in</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {members.map((member) => {
              const self = member.user_id === selfId
              const editable = !self && member.role !== 'owner' && canManage(viewer, member.role)
              return (
                <TableRow key={member.user_id}>
                  <TableCell>
                    <span className="type-strong block text-ink">
                      {member.name || member.email}
                      {self ? <StatusPill tone="flag" dot={false} mono className="ml-2 h-5 align-middle">You</StatusPill> : null}
                    </span>
                    {member.name ? <span className="block text-ink-2">{member.email}</span> : null}
                  </TableCell>
                  <TableCell>
                    {editable ? (
                      <Select
                        aria-label={`Role of ${member.name || member.email}`}
                        options={roleOptions(grantableRoles(viewer))}
                        value={member.role}
                        onValueChange={(value) => onRole(member, value as Role)}
                        selectSize="sm"
                        fullWidth={false}
                        disabled={change.isPending}
                      />
                    ) : (
                      <StatusPill tone={member.role === 'owner' ? 'info' : 'neutral'} dot={false}>
                        {ROLE_WORDS[member.role].label}
                      </StatusPill>
                    )}
                  </TableCell>
                  <TableCell className="tabular font-mono text-[0.75rem] text-ink-2 max-sm:hidden">{member.last_login_at ? day(member.last_login_at) : 'Never'}</TableCell>
                  <TableCell className="text-right">
                    {self ? (
                      <Button variant="ghost" size="sm" onClick={() => open({ kind: 'leave' })}>
                        Leave organisation
                      </Button>
                    ) : canManage(viewer, member.role) ? (
                      <Button variant="ghost" size="sm" onClick={() => open({ kind: 'remove', member })}>
                        Remove
                      </Button>
                    ) : null}
                  </TableCell>
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      </Refreshing>
      <p className="type-hint max-w-[60ch] text-ink-2">
        An organisation always has an owner. An owner&apos;s role changes only when ownership is transferred{viewer === 'owner' ? ': choose Owner as another member’s role to do that' : ''}.
      </p>

      {pending?.kind === 'transfer' ? (
        <Confirm
          open
          onClose={() => setPending(null)}
          title={`Make ${pending.member.name || pending.member.email} the owner?`}
          confirmLabel="Transfer ownership"
          typed={pending.member.email}
          typedLabel={`Type ${pending.member.email} to confirm`}
          password={askPassword}
          pending={busy}
          problem={problem}
          onConfirm={({ password }) => void transfer(pending.member, password)}
        >
          <p>They become the owner and you become an admin. Only they can give ownership back.</p>
        </Confirm>
      ) : null}
      {pending?.kind === 'remove' ? (
        <Confirm
          open
          onClose={() => setPending(null)}
          title={`Remove ${pending.member.name || pending.member.email}?`}
          confirmLabel="Remove"
          destructive
          pending={remove.isPending}
          problem={problem}
          onConfirm={() => remove.mutate(pending.member.user_id, { onSuccess: () => setPending(null), onError: (error) => setProblem(reasonWords(error)) })}
        >
          <p>They lose access to this organisation at once. Searches and lists they made stay.</p>
        </Confirm>
      ) : null}
      {pending?.kind === 'leave' ? (
        <Confirm
          open
          onClose={() => setPending(null)}
          title="Leave this organisation?"
          confirmLabel="Leave organisation"
          destructive
          pending={leave.isPending}
          problem={problem}
          onConfirm={() => leave.mutate(undefined, { onSuccess: () => loadPage('/app'), onError: (error) => setProblem(leaveProblem(error)) })}
        >
          <p>You lose access to its searches, leads and lists. An admin can invite you back.</p>
        </Confirm>
      ) : null}
    </Group>
  )
}

function InvitationsGroup({ invitations, names }: { invitations: Invitation[]; names: Map<string, string> }) {
  const meta = useMeta()
  const invite = useInvite()
  const cancel = useCancelInvitation()
  const failed = useActionFailed()
  const [resent, setResent] = useState<{ id: string; link?: string } | null>(null)
  if (invitations.length === 0) return null
  return (
    <Group title="Pending invitations">
      <Table density="comfortable">
        <TableHeader>
          <TableRow>
            <TableHead>Email</TableHead>
            <TableHead>Role</TableHead>
            <TableHead className="max-md:hidden">Invited by</TableHead>
            <TableHead className="max-sm:hidden">Sent</TableHead>
            <TableHead className="max-sm:hidden">Expires</TableHead>
            <TableHead>
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {invitations.map((invitation) => (
            <TableRow key={invitation.id}>
              <TableCell className="text-ink">{invitation.email}</TableCell>
              <TableCell>
                <StatusPill tone="neutral" dot={false}>
                  {ROLE_WORDS[invitation.role].label}
                </StatusPill>
              </TableCell>
              <TableCell className="text-ink-2 max-md:hidden">{(invitation.invited_by && names.get(invitation.invited_by)) || ''}</TableCell>
              <TableCell className="tabular font-mono text-[0.75rem] text-ink-2 max-sm:hidden">{day(invitation.created_at)}</TableCell>
              <TableCell className="tabular font-mono text-[0.75rem] text-ink-2 max-sm:hidden">{day(invitation.expires_at)}</TableCell>
              <TableCell className="whitespace-nowrap text-right">
                <Button
                  variant="ghost"
                  size="sm"
                  loading={invite.isPending && invite.variables?.email === invitation.email}
                  disabled={invite.isPending}
                  onClick={() =>
                    invite.mutate(
                      { email: invitation.email, role: invitation.role },
                      {
                        // The replacement has a new id; the link is shown once, when email is not set up.
                        onSuccess: (created) => setResent({ id: created.id, link: meta.email_mode !== 'smtp' ? created.accept_url : undefined }),
                        onError: (error) => failed('The invitation was not sent again.', error),
                      },
                    )
                  }
                >
                  Resend
                </Button>
                <Button variant="ghost" size="sm" loading={cancel.isPending && cancel.variables === invitation.id} disabled={cancel.isPending} onClick={() => cancel.mutate(invitation.id, { onError: (error) => failed('The invitation was not cancelled.', error) })}>
                  Cancel
                </Button>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {resent ? (
        resent.link ? (
          <div className="space-y-1.5">
            <p className="text-ink">Email is not set up, so send this new link yourself. The old one no longer works.</p>
            <div className="flex items-center gap-2">
              <code className="type-hint min-w-0 flex-1 truncate rounded-control border border-line bg-paper-sunk px-2 py-1.5 font-mono text-ink">{resent.link}</code>
              <CopyButton value={resent.link} label="Copy link" className="h-8" />
            </div>
          </div>
        ) : (
          <p role="status" className="text-ink-2">
            Invitation sent again.
          </p>
        )
      ) : null}
    </Group>
  )
}

/** Team and invitations. Members see the list; admins and owners change it. */
export function TeamSettings() {
  const { role, user } = useSession()
  const admin = atLeast(role, 'admin')
  const members = useMembers()
  const invitations = useInvitations(admin)
  const list = flatMembers(members.data)
  const names = new Map(list.map((member) => [member.user_id, member.name || member.email]))

  return (
    <SettingsPage title="Team">
      {!admin ? <AdminsOnly what="invite people, remove them or change roles" /> : null}
      {admin && role ? <InviteGroup viewer={role} /> : null}
      {members.isPending ? (
        <RowsSkeleton label="Loading members" />
      ) : members.isError ? (
        <QueryError what="The member list" error={members.error} retry={() => void members.refetch()} />
      ) : (
        <>
          {list.length === 1 ? <p className="say text-ink">It is just you. {admin ? 'Invite someone to share searches and lists.' : ''}</p> : null}
          <MembersGroup members={list} viewer={role} selfId={user.id} />
          {members.hasNextPage ? (
            <Button variant="outline" loading={members.isFetchingNextPage} onClick={() => void members.fetchNextPage()}>
              Show more members
            </Button>
          ) : null}
        </>
      )}
      {admin ? (
        invitations.isError ? (
          <QueryError what="Pending invitations" error={invitations.error} retry={() => void invitations.refetch()} />
        ) : (
          <InvitationsGroup invitations={invitations.data ?? []} names={names} />
        )
      ) : null}
    </SettingsPage>
  )
}
