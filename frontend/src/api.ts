import { useAuthStore } from './stores/auth'
import { arrayBufferToBase64, signRequest } from './crypto'

/**
 * The signature covers the request body, so it has to be hashable here. Strings
 * and byte buffers are; streams and FormData are not (their bytes aren't
 * knowable without consuming them), and nothing in this app sends those.
 */
function bodyBytes(body: BodyInit | null | undefined): Uint8Array {
  if (body === null || body === undefined) return new Uint8Array()
  if (typeof body === 'string') return new TextEncoder().encode(body)
  if (body instanceof Uint8Array) return body
  if (body instanceof ArrayBuffer) return new Uint8Array(body)
  if (ArrayBuffer.isView(body)) {
    return new Uint8Array(body.buffer, body.byteOffset, body.byteLength)
  }
  throw new Error(`apiFetch cannot sign a ${body.constructor.name} body`)
}

/**
 * Signed fetch wrapper. Every request gets X-Cert, X-Timestamp, X-Signature headers
 * using the active session's signing key and certificate.
 */
export async function apiFetch(path: string, options: RequestInit = {}): Promise<Response> {
  const auth = useAuthStore()
  if (!auth.signingKey || !auth.certDer) {
    throw new Error('Not authenticated')
  }

  const timestamp = Math.floor(Date.now() / 1000)
  const signature = await signRequest(
    auth.signingKey,
    (options.method ?? 'GET').toUpperCase(),
    path,
    timestamp,
    bodyBytes(options.body),
  )

  const headers = new Headers(options.headers)
  headers.set('X-Cert', arrayBufferToBase64(auth.certDer))
  headers.set('X-Timestamp', String(timestamp))
  headers.set('X-Signature', signature)

  return fetch(path, { ...options, headers })
}
