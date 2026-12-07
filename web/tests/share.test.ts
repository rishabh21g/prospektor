import { describe, expect, it } from 'vitest'
import { addressLine, proposedTitle, safeWebsite, shareChannels, websiteLabel } from '../lib/share'

const URL_ = 'https://app.test/s/AbC_dEf-123'

describe('share channels', () => {
  const channels = Object.fromEntries(shareChannels(URL_, 'Dentists in Sydney & Leeds').map((channel) => [channel.id, channel.href]))

  it('offers the five services, WhatsApp first', () => {
    expect(shareChannels(URL_, 'x').map((channel) => channel.id)).toEqual(['whatsapp', 'x', 'linkedin', 'facebook', 'email'])
  })

  it('puts the title and the link in the WhatsApp text', () => {
    expect(channels.whatsapp.startsWith('https://wa.me/?text=')).toBe(true)
    expect(new URL(channels.whatsapp).searchParams.get('text')).toBe(`Dentists in Sydney & Leeds: ${URL_}`)
  })

  it('carries the link whole, escaped, to each service', () => {
    expect(new URL(channels.x).searchParams.get('url')).toBe(URL_)
    expect(new URL(channels.x).searchParams.get('text')).toBe('Dentists in Sydney & Leeds')
    expect(new URL(channels.linkedin).searchParams.get('url')).toBe(URL_)
    expect(new URL(channels.facebook).searchParams.get('u')).toBe(URL_)
    expect(channels.email).toBe(`mailto:?subject=${encodeURIComponent('Dentists in Sydney & Leeds')}&body=${encodeURIComponent(URL_)}`)
  })

  it('is plain https and mailto addresses, nothing else', () => {
    for (const href of Object.values(channels)) expect(/^(https:\/\/|mailto:)/.test(href)).toBe(true)
  })
})

describe('share helpers', () => {
  it('cuts a proposed title to 120 characters', () => {
    expect(proposedTitle('  dentist   in Sydney ')).toBe('dentist in Sydney')
    expect(proposedTitle('x'.repeat(200))).toHaveLength(120)
  })

  it('links only web addresses', () => {
    expect(safeWebsite('https://www.smile.example/')).toBe('https://www.smile.example/')
    expect(safeWebsite('javascript:alert(1)')).toBeNull()
    expect(safeWebsite('not a url')).toBeNull()
    expect(safeWebsite(null)).toBeNull()
    expect(websiteLabel('https://www.smile.example/contact')).toBe('smile.example')
  })

  it('writes an address from the parts there are', () => {
    expect(addressLine({ address: '1 George St', locality: 'Sydney', region: 'NSW', postcode: '2000', country: 'AU' })).toBe('1 George St, Sydney, NSW 2000, AU')
    expect(addressLine({ locality: 'Leeds' })).toBe('Leeds')
    expect(addressLine({})).toBe('')
  })
})
