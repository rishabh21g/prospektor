import type { Metadata } from 'next'
import { ApiKeySettings } from '@/components/settings/api-keys'

export const metadata: Metadata = { title: 'API keys' }

export default function ApiKeysPage() {
  return <ApiKeySettings />
}
