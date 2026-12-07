'use client'

import { PILLS } from '@/components/settings/look'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/wensity/tabs'
import { OrgsTable } from './orgs-table'
import { UsersTable } from './users-table'

/** The platform admin's two lists. Each tab loads its own, the first time it is opened. */
export function AdminSection() {
  return (
    <Tabs defaultValue="users" variant="underline" className={PILLS}>
      <TabsList aria-label="Admin">
        <TabsTrigger value="users">Users</TabsTrigger>
        <TabsTrigger value="orgs">Organisations</TabsTrigger>
      </TabsList>
      <TabsContent value="users" className="pt-6">
        <UsersTable />
      </TabsContent>
      <TabsContent value="orgs" className="pt-6">
        <OrgsTable />
      </TabsContent>
    </Tabs>
  )
}
