import { describe, expect, it } from 'vitest'
import { ApiError } from '../lib/api-error'
import { icpFailure, icpFinished, icpStartError } from '../lib/client/queries/icp'

describe('reading the website for a description', () => {
  it('stops polling only when the job is done or failed', () => {
    expect(icpFinished({ status: 'queued' })).toBe(false)
    expect(icpFinished({ status: 'running' })).toBe(false)
    expect(icpFinished({ status: 'done' })).toBe(true)
    expect(icpFinished({ status: 'failed' })).toBe(true)
    expect(icpFinished(undefined)).toBe(false)
  })

  it('says each failure as a different plain sentence', () => {
    const sentences = (['robots', 'blocked', 'error', 'model_refused'] as const).map(icpFailure)
    expect(new Set(sentences).size).toBe(4)
    expect(icpFailure('robots')).toMatch(/robots\.txt/)
  })

  it("shows the API's reason for a refused address, and a way on when the service is down", () => {
    const refused = new ApiError({ status: 422, code: 'validation_failed', message: 'The request is not valid.', fields: { url: 'That address is not a public website.' } })
    expect(icpStartError(refused)).toBe('That address is not a public website.')
    expect(icpStartError(new ApiError({ status: 503, code: 'feature_unavailable', message: 'x' }))).toMatch(/Skip this step/)
  })
})
