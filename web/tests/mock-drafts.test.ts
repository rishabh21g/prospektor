import { afterEach, beforeAll, describe, expect, it } from 'vitest'
import { draft } from '../lib/mock/drafts'
import { balanceOf, caller, DEMO_EMAIL, DEMO_PASSWORD, login, MockError } from '../lib/mock/store'
import * as world from '../lib/mock/world'

let token = ''
let leadId = ''

describe('the mock email drafts', () => {
  beforeAll(() => {
    token = login({ email: DEMO_EMAIL, password: DEMO_PASSWORD })
    leadId = world.leads(caller(token), new URLSearchParams('')).data[0].id
  })
  afterEach(() => {
    delete process.env.PROSPEKTOR_MOCK_NO_AI
  })

  it('charges one credit for a model draft and one more for its follow-ups', () => {
    const before = balanceOf(caller(token).orgId)
    const single = draft(token, leadId, { sender_name: 'Priya' })
    expect([single.generated_by, single.credits_charged, single.sequence.length, single.gate.passed]).toEqual(['model', 1, 0, true])
    const sequence = draft(token, leadId, { sender_name: 'Priya', sequence: true })
    expect([sequence.credits_charged, sequence.sequence.map((step) => step.delay_days)]).toEqual([2, [3, 7]])
    expect(balanceOf(caller(token).orgId)).toBe(before - 3)
  })

  it('reports an unsigned draft in its gate, and answers with a free template when no AI is set up', () => {
    expect(draft(token, leadId, {}).gate).toEqual({ passed: false, issues: ['It is not signed: add your name before you send it.'] })
    process.env.PROSPEKTOR_MOCK_NO_AI = '1'
    const template = draft(token, leadId, { sender_name: 'Priya' })
    expect([template.generated_by, template.credits_charged, template.model, template.facts_used]).toEqual(['template', 0, null, []])
  })

  it('answers an unknown lead with not found', () => {
    expect(() => draft(token, 'lead_unknown', {})).toThrow(MockError)
  })
})
