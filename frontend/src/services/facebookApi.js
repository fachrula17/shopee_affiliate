export function resolveApiBase() {
  const configured = (import.meta.env.VITE_API_BASE_URL || '').trim().replace(/\/+$/, '')

  if (typeof window !== 'undefined') {
    const origin = window.location.origin.replace(/\/+$/, '')
    if (!configured || configured === origin) {
      if (window.location.hostname === 'shopeeaffiliatefrontend.vercel.app') {
        return 'https://shopeeaffiliateapi.vercel.app'
      }
      if (['localhost', '127.0.0.1'].includes(window.location.hostname)) {
        return 'http://localhost:8000'
      }
    }
  }

  return configured || 'http://localhost:8000'
}

export async function parseJsonResponse(response, fallbackError = 'Respons server tidak valid.') {
  const contentType = (response.headers.get('content-type') || '').toLowerCase()
  const rawText = await response.text()
  const trimmed = rawText.trim()

  if (trimmed.startsWith('<') || (contentType && !contentType.includes('json'))) {
    throw new Error(
      `Endpoint mengembalikan HTML (${response.url || resolveApiBase()}), bukan JSON. ` +
      'Pastikan backend FastAPI berjalan dan VITE_API_BASE_URL mengarah ke URL backend (mis. http://localhost:8000 atau https://shopeeaffiliateapi.vercel.app).'
    )
  }

  let data = {}
  if (trimmed) {
    try {
      data = JSON.parse(trimmed)
    } catch {
      throw new Error(fallbackError)
    }
  }

  if (!response.ok) {
    throw new Error(data.detail || data.message || fallbackError)
  }

  return data
}

export async function startFacebookOAuth() {
  const api = resolveApiBase()
  const response = await fetch(`${api}/oauth/facebook/start`)
  const data = await parseJsonResponse(response, 'Gagal memulai otorisasi Facebook.')

  if (!data.authorization_url) {
    throw new Error(data.detail || 'URL otorisasi Facebook tidak tersedia.')
  }

  return data
}

export async function refreshFacebookAccountToken(accountId) {
  const api = resolveApiBase()
  const response = await fetch(`${api}/facebook-accounts/${accountId}/refresh`, {
    method: 'POST',
  })
  return parseJsonResponse(response, 'Gagal memverifikasi token Facebook.')
}

export async function publishFacebookJobRequest(jobId, allowRetry = false) {
  const api = resolveApiBase()
  const response = await fetch(`${api}/publishing/facebook/jobs/${jobId}/publish`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ allow_retry: allowRetry }),
  })
  return parseJsonResponse(response, 'Gagal mempublikasikan ke Facebook.')
}

export async function publishApprovedFacebookBatch(limit = 10) {
  const api = resolveApiBase()
  const response = await fetch(`${api}/publishing/facebook/process-approved`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ limit }),
  })
  return parseJsonResponse(response, 'Gagal memproses antrean Facebook.')
}
