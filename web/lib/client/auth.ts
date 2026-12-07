/* One typed function per auth endpoint of docs/07-api/api-v2.md §4, typed by the generated
   contract (lib/types/api.ts). */

import type { Credits, LoginRequest, Meta, ResetPasswordRequest, SessionInfo, SignupRequest } from '@/lib/types/api'
import { api, setCsrfToken } from './api'

/** Every call that creates a session returns its CSRF token; keep the newest. */
function remember(session: SessionInfo): SessionInfo {
  setCsrfToken(session.csrf_token)
  return session
}

const anonymous = { redirectOn401: false } as const

export const signUp = (body: SignupRequest) =>
  api<SessionInfo>('/auth/signup', { method: 'POST', body, ...anonymous }).then(remember)

export const signIn = (body: LoginRequest) =>
  api<SessionInfo>('/auth/login', { method: 'POST', body, ...anonymous }).then(remember)

export const signOut = () => api<void>('/auth/logout', { method: 'POST', ...anonymous })

export const getSession = (signal?: AbortSignal) => api<SessionInfo>('/auth/session', { signal }).then(remember)

export const switchOrg = (orgId: string) =>
  api<SessionInfo>('/auth/switch-org', { method: 'POST', body: { org_id: orgId } }).then(remember)

export const forgotPassword = (email: string) =>
  api<Record<string, never>>('/auth/password/forgot', { method: 'POST', body: { email }, ...anonymous })

export const resetPassword = (body: ResetPasswordRequest) =>
  api<SessionInfo>('/auth/password/reset', { method: 'POST', body, ...anonymous }).then(remember)

export const verifyEmail = (token: string) =>
  api<void>('/auth/email/verify', { method: 'POST', body: { token }, ...anonymous })

export const resendVerification = () => api<Record<string, never>>('/auth/email/resend', { method: 'POST' })

export const getMeta = (signal?: AbortSignal) => api<Meta>('/meta', { signal, ...anonymous })

export const getCredits = (signal?: AbortSignal) => api<Credits>('/credits', { signal })
