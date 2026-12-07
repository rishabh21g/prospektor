import { describe, expect, it } from 'vitest'
import type { Costs } from '../lib/types/api'
import type { LedgerEntry, UsageRow } from '../lib/types/settings'
import { actorWords, breakdown, dailySeries, dayWindow, ledgerCsv, ledgerWhat, shortDay, signed, sumOf } from '../lib/usage'

const COSTS: Costs = { per_lead: 1, per_scored_lead: 2, per_verified_email: 1, per_found_email: 3, per_enrich: 1, per_draft: 1, paid_calls: {}, placeholder: true }
const row = (day: string, metric: string, value: number): UsageRow => ({ day, metric, value, est_cost_usd: 0 })
const entry = (over: Partial<LedgerEntry>): LedgerEntry => ({ id: 1, delta: -50, kind: 'settle', reason: '', actor: { type: 'system', id: null }, created_at: '2026-10-07T10:00:00Z', ...over })

describe('dayWindow', () => {
  it('is the last 30 UTC days, today included', () => {
    expect(dayWindow(new Date('2026-10-07T23:30:00Z'))).toEqual({ from: '2026-09-08', to: '2026-10-07' })
  })

  it('crosses a year boundary', () => {
    expect(dayWindow(new Date('2027-01-02T00:00:00Z'), 3)).toEqual({ from: '2026-12-31', to: '2027-01-02' })
  })
})

describe('dailySeries', () => {
  it('fills the days the API left out with zero and ignores other metrics', () => {
    const rows = [row('2026-10-02', 'credits_spent', 40), row('2026-10-02', 'leads', 40), row('2026-10-04', 'credits_spent', 7)]
    expect(dailySeries(rows, '2026-10-01', '2026-10-04')).toEqual([
      { day: '2026-10-01', value: 0 },
      { day: '2026-10-02', value: 40 },
      { day: '2026-10-03', value: 0 },
      { day: '2026-10-04', value: 7 },
    ])
  })

  it('adds rows of the same day, as a grouping by another dimension would send them', () => {
    expect(dailySeries([row('2026-10-01', 'credits_spent', 3), row('2026-10-01', 'credits_spent', 4)], '2026-10-01', '2026-10-01')).toEqual([{ day: '2026-10-01', value: 7 }])
  })

  it('is empty when the window is backwards', () => {
    expect(dailySeries([], '2026-10-04', '2026-10-01')).toEqual([])
  })
})

describe('breakdown', () => {
  it('multiplies counted units by the cost and leaves out what was not used', () => {
    const rows = [row('2026-10-01', 'credits_spent', 160), row('2026-10-01', 'leads', 100), row('2026-10-02', 'verified_emails', 60)]
    const result = breakdown(rows, COSTS)
    expect(result.spent).toBe(160)
    expect(result.lines.map((line) => [line.key, line.units, line.credits])).toEqual([['leads', 100, 100], ['verified_emails', 60, 60]])
    expect(result.other).toBe(0)
  })

  it('puts spent credits the lines do not explain under other, never a negative', () => {
    expect(breakdown([row('2026-10-01', 'credits_spent', 130), row('2026-10-01', 'leads', 100)], COSTS).other).toBe(30)
    expect(breakdown([row('2026-10-01', 'credits_spent', 90), row('2026-10-01', 'leads', 100)], COSTS).other).toBe(0)
  })

  it('is empty for no rows', () => {
    expect(breakdown([], COSTS)).toEqual({ spent: 0, lines: [], other: 0 })
    expect(sumOf([], 'credits_spent')).toBe(0)
  })
})

describe('ledger wording', () => {
  it('names the starting grant, a search and an operator grant', () => {
    expect(ledgerWhat(entry({ kind: 'grant', reason: 'signup' }))).toBe('Starting credits')
    expect(ledgerWhat(entry({ kind: 'settle', metric: 'lead', units: 1250 }))).toBe('Search, 1,250 businesses')
    expect(ledgerWhat(entry({ kind: 'grant', reason: 'Pilot top-up' }))).toBe('Credits added: Pilot top-up')
    expect(ledgerWhat(entry({ kind: 'reserve' }))).toBe('Held for a search')
    expect(ledgerWhat(entry({ kind: 'something_new' }))).toBe('something new')
  })

  it('signs credits with a real minus', () => {
    expect([signed(500), signed(-1250), signed(0)]).toEqual(['+500', '−1,250', '0'])
  })

  it('names who wrote an entry', () => {
    const names = new Map([['usr_1', 'Priya Shah']])
    expect(actorWords({ type: 'user', id: 'usr_1' }, names)).toBe('Priya Shah')
    expect(actorWords({ type: 'user', id: 'usr_gone' }, names)).toBe('A former member')
    expect(actorWords({ type: 'api_key', id: 'key_1' }, names)).toBe('An API key')
    expect(actorWords({ type: 'operator', id: null }, names)).toBe('Prospektor')
  })

  it('writes CSV that a spreadsheet will not run as a formula', () => {
    const csv = ledgerCsv([entry({ kind: 'grant', delta: 500, reason: '=HYPERLINK("x")' }), entry({ search_id: 'srch_1', metric: 'lead', units: 50 })], new Map())
    const lines = csv.trimEnd().split('\r\n')
    expect(lines[0]).toBe('date,what,kind,search_id,by,credits')
    expect(lines[1]).toContain('"Credits added: =HYPERLINK(""x"")"')
    expect(lines[2]).toBe('"2026-10-07T10:00:00Z","Search, 50 businesses","settle","srch_1","Prospektor",-50')
  })
})

describe('shortDay', () => {
  it('is the day and month in UTC', () => {
    expect(shortDay('2026-10-07')).toBe('7 Oct')
  })
})
