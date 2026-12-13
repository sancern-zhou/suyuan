import { authFetch } from '@/auth/http.js'

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '')

/**
 * Report the actual browser result of one workbench view request.
 *
 * The server registered the request with the trusted session, run, user and
 * business object; this call only submits the result.  A receipt proves the
 * page rendered (or rejected) the view request, never a business submission.
 */
export async function postWorkbenchViewReceipt(sessionId, receipt) {
  if (!sessionId || !receipt?.request_id) return null
  const response = await authFetch(
    `${API_BASE_URL}/agent/${encodeURIComponent(sessionId)}/workbench/view-receipts`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(receipt)
    }
  )
  if (!response.ok) throw new Error(`view receipt rejected: ${response.status}`)
  return response.json()
}
