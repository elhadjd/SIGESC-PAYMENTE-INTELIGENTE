const API_BASE = import.meta.env.VITE_API_BASE ?? '/api/v1'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

function authHeaders(): HeadersInit {
  const token = localStorage.getItem('zpi_token')
  return token ? { Authorization: `Bearer ${token}` } : {}
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (!headers.has('Content-Type') && !(init.body instanceof FormData)) {
    headers.set('Content-Type', 'application/json')
  }
  const auth = authHeaders()
  Object.entries(auth).forEach(([k, v]) => headers.set(k, v as string))

  const res = await fetch(`${API_BASE}${path}`, { ...init, headers })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = body.detail ?? JSON.stringify(body)
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, typeof detail === 'string' ? detail : JSON.stringify(detail))
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export const api = {
  login: (email: string, password: string) =>
    request<{ access_token: string; expires_in: number }>('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    }),
  me: () =>
    request<{ id: string; email: string; full_name: string; tenant_id: string }>('/auth/me'),
  bootstrap: (payload: Record<string, string>) =>
    request('/auth/bootstrap', { method: 'POST', body: JSON.stringify(payload) }),
  listDocuments: (params: Record<string, string | number | undefined>) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== '') q.set(k, String(v))
    })
    return request<{
      items: DocumentItem[]
      total: number
      page: number
      page_size: number
    }>(`/documents?${q}`)
  },
  getDocument: (id: string) => request<DocumentDetail>(`/documents/${id}`),
  getAnalysis: (id: string) => request<AnalysisDetail>(`/analyses/${id}`),
  manualReview: (page = 1) =>
    request<{ items: DocumentItem[]; total: number }>(
      `/documents/manual-review/queue?page=${page}`,
    ),
  listApplications: () => request<Application[]>(`/applications`),
  createApplication: (body: { name: string; slug: string; description?: string }) =>
    request<Application>('/applications', { method: 'POST', body: JSON.stringify(body) }),
  listCredentials: (appId: string) => request<Credential[]>(`/applications/${appId}/credentials`),
  createCredential: (appId: string, name: string) =>
    request<CredentialCreated>(`/applications/${appId}/credentials`, {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),
  revokeCredential: (appId: string, credId: string) =>
    request(`/applications/${appId}/credentials/${credId}/revoke`, { method: 'POST' }),
  rotateCredential: (appId: string, credId: string) =>
    request<CredentialCreated>(`/applications/${appId}/credentials/${credId}/rotate`, {
      method: 'POST',
    }),
  settings: () => request<PlatformSettings>('/settings'),
  documentFileUrl: (id: string) => `${API_BASE}/documents/${id}/file`,
}

export type DocumentItem = {
  id: string
  application_id: string
  original_filename: string
  mime_type: string
  size_bytes: number
  sha256: string
  status: string
  external_reference: string | null
  expected_reference: string | null
  created_at: string
  processed_at: string | null
}

export type DocumentDetail = DocumentItem & {
  tenant_id: string
  extension: string
  page_count: number | null
  error_message: string | null
  expected_amount: string | null
  expected_currency: string | null
  expected_beneficiary: string | null
  expected_account: string | null
  expected_date: string | null
  updated_at: string
  latest_analysis_id: string | null
}

export type AnalysisDetail = {
  id: string
  document_id: string
  application_id: string
  document_quality_score: number | null
  fraud_risk_score: number | null
  financial_verification_status: string
  processing_status: string
  summary: string | null
  engine_version: string
  created_at: string
  updated_at: string
  extracted_fields: Array<{
    field_name: string
    field_value: string | null
    confidence: number | null
    page_number: number | null
    evidence_text: string | null
    source: string
  }>
  verification_checks: Array<{
    check_name: string
    result: string
    expected_value: string | null
    actual_value: string | null
    message: string | null
    score: number | null
  }>
  fraud_alerts: Array<{
    alert_code: string
    severity: string
    message: string
    evidence: string | null
    score_contribution: number
  }>
}

export type Application = {
  id: string
  tenant_id: string
  name: string
  slug: string
  description: string | null
  status: string
  webhook_url: string | null
  created_at: string
  updated_at: string
}

export type Credential = {
  id: string
  name: string
  key_prefix: string
  status: string
  last_used_at: string | null
  created_at: string
  revoked_at: string | null
}

export type CredentialCreated = Credential & { api_key: string; message: string }

export type PlatformSettings = {
  app_name: string
  max_upload_bytes: number
  max_pdf_pages: number
  allowed_extensions: string[]
  ocr_engine: string
  rate_limit_per_minute: number
  extras: Record<string, string>
}
