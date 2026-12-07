import { describe, expect, it } from 'vitest'
import { mailLines } from '@/lib/format'

describe('mailLines', () => {
  it('names the provider first, then the sender, SPF and the DMARC policy', () => {
    expect(mailLines({ provider: 'google', provider_name: 'Google Workspace', spf: true, dmarc: 'reject', sender: 'SendGrid' })).toEqual([
      'Mailboxes are on Google Workspace.',
      'It sends through SendGrid.',
      'It publishes SPF.',
      'Mail that fails its checks is refused (DMARC reject).',
    ])
  })

  it('does not repeat a sender that is the mailbox provider, and says what is missing', () => {
    expect(mailLines({ provider: 'microsoft', provider_name: 'Microsoft 365', spf: false, dmarc: null, sender: 'Microsoft 365' })).toEqual([
      'Mailboxes are on Microsoft 365.',
      'It publishes no SPF record.',
      'It publishes no DMARC policy.',
    ])
  })

  it('says plainly when a domain takes no mail', () => {
    expect(mailLines({ provider: 'none', spf: false })).toEqual(['This domain has no mail server, so it does not receive email.'])
  })
})
