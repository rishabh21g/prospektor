'use client'

import { useState } from 'react'
import { createSelectionStore } from '@/lib/selection'
import type { LeadsPage } from '@/lib/types/api'
import { LeadsPanel } from './leads-panel'

/** Every business the organisation has found, newest first. */
export function AllLeads({ initial, emptyAction }: { initial?: { page: LeadsPage; viewKey: string }; emptyAction: React.ReactNode }) {
  const [store] = useState(() => createSelectionStore())
  return (
    <LeadsPanel
      initial={initial}
      ready
      running={false}
      scored
      store={store}
      quick={[
        { key: 'has_email', label: 'Has email' },
        { key: 'verified', label: 'Verified' },
        { key: 'has_phone', label: 'Has phone' },
      ]}
      emptySays="Businesses you find will collect here."
      emptyAction={emptyAction}
      label="All businesses"
      tableKind="leads"
    />
  )
}
