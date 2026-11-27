
const API_BASE = (
  import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000/api'
).replace(/\/$/, '')

async function request(path, options = {}) {
  let response

  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers: {
        Accept: 'application/json',
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
      },
    })
  } catch (error) {
    throw new Error(
      `Cannot reach the Revenue Assurance API at ${API_BASE}. ${error.message}`
    )
  }

  const body = await response.json().catch(() => ({}))

  if (!response.ok) {
    const message =
      body.detail || body.error || `API request failed (${response.status})`

    throw new Error(message)
  }

  return body
}

export async function fetchHealth() {
  return request('/health')
}

export async function fetchFindings() {
  const result = await request('/findings?limit=500&offset=0')
  return result.findings || []
}

export async function fetchPipeline() {
  return request('/pipeline')
}

export async function updateFindingStatus(id, status, note = null) {
  const numericId = Number(String(id).replace(/^RA-/i, ''))

  if (!Number.isSafeInteger(numericId) || numericId <= 0) {
    throw new Error(`Invalid finding identifier: ${id}`)
  }

  return request(`/findings/${numericId}/status`, {
    method: 'PATCH',
    body: JSON.stringify({
      status,
      note,
      actor: 'revenue_assurance_dashboard',
    }),
  })
}
