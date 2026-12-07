import {
  AuthProfile,
  AuthUser,
  LoginRequest,
  LoginResponse,
  RegisterRequest,
  RegisterResponse,
  SessionListResponse,
} from './types/session'
import { AdminAnalyticsSummary } from './types/admin'

export const API_BASE = (import.meta as any).env?.VITE_API_BASE || 'http://localhost:8000'

// Access token storage
let accessToken: string | null = localStorage.getItem('sable_access_token')

export function setAccessToken(token: string) {
  accessToken = token
  localStorage.setItem('sable_access_token', token)
}

export function clearAccessToken() {
  accessToken = null
  localStorage.removeItem('sable_access_token')
}

export function getAccessToken(): string | null {
  return accessToken
}

export type RunInfo = {
  id: string
  status: string
  queue_reason?: 'waiting_for_admission' | 'dispatch_retry' | 'dispatching' | 'waiting_for_worker' | null
  queue_retry_at?: string | null
  created_at: string
  updated_at: string
  prompt?: string | null
  exit_reason?: string | null
  summary_available: boolean
  results_available: boolean
  paths?: Record<string, string>
  note?: string | null
  user_id?: string | null
  username?: string | null
  session_id?: string | null
  starting_molecules?: string[]
  run_id?: string
}

export type RunEvent = {
  ts?: string
  event?: string
  action?: string
  level?: string
  message?: string
  data?: unknown
  [key: string]: unknown
}

export type RunResults = unknown

export type BoltzProvider = 'self_hosted' | 'platform'
export type BoltzExecutionPreference = 'auto' | 'prediction' | 'library_screen'
export type BoltzMetric =
  | 'binding_affinity'
  | 'boltz_binding_confidence'
  | 'boltz_optimization_score'
  | 'boltz_structure_confidence'

export type ProviderCredential = {
  id: string
  provider: string
  name: string
  key_hint: string
  status: string
  last_validated_at: string | null
  created_at: string
  updated_at: string
}

export type ProviderCredentialCreate = {
  provider?: 'boltz_platform'
  name: string
  api_key: string
  validate?: boolean
}

export type BoltzAccessStatus = 'not_requested' | 'pending' | 'approved' | 'denied'

export type BoltzSettings = {
  access_status: BoltzAccessStatus
  can_use_self_hosted: boolean
  requested_at: string | null
  reviewed_at: string | null
  provider: BoltzProvider | null
  credential_id: string | null
  execution_preference: BoltzExecutionPreference
  metrics: BoltzMetric[]
}

export type BoltzSettingsUpdate = {
  provider: BoltzProvider
  credential_id?: string
  execution_preference: BoltzExecutionPreference
  metrics: BoltzMetric[]
}

export type AdminBoltzUser = BoltzSettings & {
  user_id: string
  email: string
  username: string
}

export type ProviderJob = {
  id: string
  provider: string
  execution_kind: string
  status: string
  total_items: number
  completed_items: number
  failed_items: number
  error_code: string | null
  error_message: string | null
  submitted_at: string
  last_polled_at: string | null
  completed_at: string | null
}

export type RunPlotArtifact = {
  name: string
  path: string
  size_bytes: number
}

export type GenerateRunPlotsResponse = {
  generated: boolean
  workflow_id?: string
  checkpoint: string
  output_dir: string
  plot_count: number
}

async function request<T>(path: string, init?: RequestInit, parse: 'json' | 'text' = 'json'): Promise<T> {
  const headers = new Headers(init?.headers || {})

  // Add authorization token if available
  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`)
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
  })

  if (!res.ok) {
    const body = await res.text()
    let message = body || res.statusText
    try {
      const payload = JSON.parse(body) as { detail?: unknown }
      if (typeof payload.detail === 'string') message = payload.detail
    } catch {
      // Keep non-JSON response text as the error message.
    }
    throw new Error(message)
  }
  if (parse === 'text') {
    return res.text() as unknown as T
  }
  if (res.status === 204) {
    return undefined as T
  }
  return res.json() as Promise<T>
}

export async function getRun(id: string): Promise<RunInfo> {
  return request<RunInfo>(`/runs/${id}`)
}

export async function listRunProviderJobs(id: string): Promise<ProviderJob[]> {
  return request<ProviderJob[]>(`/runs/${id}/provider-jobs`)
}

// ==================== Provider Credentials ====================

export async function listProviderCredentials(): Promise<ProviderCredential[]> {
  return request<ProviderCredential[]>('/provider-credentials')
}

export async function createProviderCredential(
  payload: ProviderCredentialCreate
): Promise<ProviderCredential> {
  return request<ProviderCredential>('/provider-credentials', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export async function validateProviderCredential(id: string): Promise<ProviderCredential> {
  return request<ProviderCredential>(`/provider-credentials/${id}/validate`, {
    method: 'POST',
  })
}

export async function deleteProviderCredential(id: string): Promise<void> {
  await request(`/provider-credentials/${id}`, { method: 'DELETE' })
}

// ==================== Boltz Account Settings ====================

export async function getBoltzSettings(): Promise<BoltzSettings> {
  return request<BoltzSettings>('/auth/boltz-settings')
}

export async function requestSelfHostedBoltzAccess(): Promise<BoltzSettings> {
  return request<BoltzSettings>('/auth/boltz-access-request', { method: 'POST' })
}

export async function updateBoltzSettings(payload: BoltzSettingsUpdate): Promise<BoltzSettings> {
  return request<BoltzSettings>('/auth/boltz-settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export async function listAdminBoltzUsers(): Promise<AdminBoltzUser[]> {
  return request<AdminBoltzUser[]>('/admin/users/boltz-access')
}

export async function reviewBoltzAccess(
  userId: string,
  status: 'approved' | 'denied'
): Promise<AdminBoltzUser> {
  return request<AdminBoltzUser>(`/admin/users/${userId}/boltz-access`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status }),
  })
}

// ==================== Admin Run Inspection ====================

export async function listAdminRuns(limit = 100, offset = 0): Promise<RunInfo[]> {
  const params = new URLSearchParams()
  params.set('limit', limit.toString())
  params.set('offset', offset.toString())
  const data = await request<{ runs: RunInfo[] }>(`/admin/runs?${params}`)
  return data.runs
}

export async function getCheckpoints(id: string): Promise<string[]> {
  return request<string[]>(`/runs/${id}/checkpoints`)
}

export async function getCheckpointText(id: string, filename: string): Promise<string> {
  return request<string>(
    `/runs/${id}/checkpoints/${encodeURIComponent(filename)}`,
    undefined,
    'text'
  )
}

export async function getRunResults(id: string): Promise<RunResults | null> {
  try {
    return await request<RunResults>(`/runs/${id}/artifacts/results.json`)
  } catch (error) {
    return null
  }
}

export async function getRunSummary(id: string): Promise<string | null> {
  try {
    return await request<string>(`/runs/${id}/artifacts/summary.txt`, undefined, 'text')
  } catch (error) {
    return null
  }
}

export async function listRunPlots(id: string): Promise<RunPlotArtifact[]> {
  try {
    const data = await request<{ plots: RunPlotArtifact[] }>(`/runs/${id}/artifacts/plots`)
    return data.plots
  } catch (error) {
    return []
  }
}

export function getRunPlotUrl(id: string, plotPath: string): string {
  const base = API_BASE.replace(/\/$/, '')
  const encodedPath = plotPath
    .split('/')
    .filter(Boolean)
    .map((part) => encodeURIComponent(part))
    .join('/')

  const url = new URL(`${base}/runs/${id}/artifacts/plots/${encodedPath}`, window.location.origin)
  const token = getAccessToken()
  if (token) {
    url.searchParams.set('access_token', token)
  }
  return url.toString()
}

export async function generateRunPlots(id: string): Promise<GenerateRunPlotsResponse> {
  return request<GenerateRunPlotsResponse>(`/runs/${id}/artifacts/plots/generate`, {
    method: 'POST',
  })
}

export async function getRunLogs(id: string, limit = 500): Promise<RunEvent[]> {
  try {
    const data = await request<{ events: RunEvent[] }>(`/runs/${id}/logs?limit=${limit}`)
    return data.events
  } catch (error) {
    return []
  }
}

export function openEventStream(id: string, onEvent: (evt: RunEvent) => void): () => void {
  const base = API_BASE.replace(/\/$/, '')
  const url = new URL(`${base}/runs/${id}/events`, window.location.origin)
  const token = getAccessToken()
  if (token) {
    url.searchParams.set('access_token', token)
  }
  const es = new EventSource(url.toString())
  es.onmessage = (e) => {
    try {
      const data = JSON.parse(e.data) as RunEvent
      onEvent(data)
    } catch {}
  }
  es.onerror = () => {
    /* browser retries automatically */
  }
  return () => es.close()
}

export async function deleteRun(id: string): Promise<void> {
  await request(`/runs/${id}`, { method: 'DELETE' })
}


// ==================== Session Management ====================

export async function login(req: LoginRequest): Promise<LoginResponse> {
  const response = await request<LoginResponse>('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  })
  setAccessToken(response.access_token)
  return response
}

export async function registerUser(req: RegisterRequest): Promise<RegisterResponse> {
  const response = await request<RegisterResponse>('/auth/register', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  })
  return response
}

export async function logout(): Promise<void> {
  await request('/auth/logout', { method: 'POST' })
  clearAccessToken()
}

export async function getCurrentUser(): Promise<AuthUser> {
  return request<AuthUser>('/auth/me')
}

export async function listUserSessions(): Promise<SessionListResponse> {
  return request<SessionListResponse>('/auth/sessions')
}

export async function getAuthProfile(): Promise<AuthProfile> {
  const [user, sessionList] = await Promise.all([
    getCurrentUser(),
    listUserSessions().catch(() => ({ sessions: [], total: 0 } as SessionListResponse)),
  ])

  return {
    user,
    session: sessionList.sessions[0] ?? null,
  }
}


// ==================== Admin Analytics ====================

export async function getAdminAnalyticsSummary(): Promise<AdminAnalyticsSummary> {
  return request<AdminAnalyticsSummary>('/admin/analytics/summary')
}

