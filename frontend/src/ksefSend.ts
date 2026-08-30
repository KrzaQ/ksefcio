/**
 * Sending an invoice to KSeF (interactive session).
 *
 * The session key is generated here and wrapped with the Ministry's public key,
 * so the invoice XML is encrypted in the browser and the ksefcio backend only
 * ever proxies ciphertext — the same property the rest of the app has.
 *
 * Flow, per KSeF's OpenAPI:
 *   GET  /security/public-key-certificates   pick usage=SymmetricKeyEncryption
 *   POST /sessions/online                    wrapped AES-256 key + 16-byte IV
 *   POST /sessions/online/{ref}/invoices     hashes + sizes + ciphertext
 *   GET  /sessions/{ref}/invoices/{ref}      poll until status != 150
 *   POST /sessions/online/{ref}/close        asks KSeF to build the session UPO
 */
import { fromBER } from 'asn1js'
import { Certificate } from 'pkijs'

import { apiFetch } from './api'
import { arrayBufferToBase64 } from './crypto'

/** KSeF's in-progress status. Anything else is terminal. */
const STATUS_IN_PROGRESS = 150
const STATUS_SUCCESS = 200

const POLL_INTERVAL_MS = 2000
const POLL_ATTEMPTS = 30

export interface SendResult {
  ksefNumber: string
  invoiceNumber?: string
  acquisitionDate?: string
  upoDownloadUrl?: string
  sessionReference: string
}

/** A KSeF rejection carrying the validation detail, which is the useful part. */
export class KsefSendError extends Error {
  statusCode: number
  details: string[]

  constructor(message: string, statusCode: number, details: string[] = []) {
    super(message)
    this.name = 'KsefSendError'
    this.statusCode = statusCode
    this.details = details
  }
}

interface EncryptionCertificate {
  certificate: string // base64 DER
  publicKeyId: string
  usage?: string[]
  validFrom?: string
  validTo?: string
}

function ksefHeaders(accessToken: string): HeadersInit {
  return {
    'Content-Type': 'application/json',
    'Authorization': `Bearer ${accessToken}`,
  }
}

async function ksefJson(path: string, accessToken: string, body?: unknown): Promise<any> {
  const res = await apiFetch(`/api/ksef${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: ksefHeaders(accessToken),
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  })
  if (!res.ok) {
    const text = await res.text()
    throw new KsefSendError(`KSeF ${path}: HTTP ${res.status} — ${text}`, res.status)
  }
  return res.json()
}

/**
 * The Ministry's current key for wrapping session keys.
 *
 * Web Crypto cannot import an X.509 certificate directly, so the
 * SubjectPublicKeyInfo is extracted with pkijs first — the same approach
 * crypto.ts uses for the user's own certificate.
 */
export async function fetchEncryptionKey(
  accessToken: string,
): Promise<{ publicKey: CryptoKey; publicKeyId: string }> {
  const certs: EncryptionCertificate[] = await ksefJson('/security/public-key-certificates', accessToken)

  const usable = certs.filter(c => c.usage?.includes('SymmetricKeyEncryption'))
  if (usable.length === 0) {
    throw new KsefSendError('KSeF nie udostępnia certyfikatu do szyfrowania klucza sesji', 0)
  }
  // Newest validFrom wins, per the KSeF docs.
  usable.sort((a, b) => (a.validFrom ?? '').localeCompare(b.validFrom ?? ''))
  const chosen = usable[usable.length - 1]!

  const der = Uint8Array.from(atob(chosen.certificate), c => c.charCodeAt(0))
  const asn1 = fromBER(der.buffer as ArrayBuffer)
  if (asn1.offset === -1) throw new KsefSendError('Nieprawidłowy certyfikat szyfrujący KSeF', 0)
  const spki = new Certificate({ schema: asn1.result }).subjectPublicKeyInfo.toSchema().toBER(false)

  const publicKey = await window.crypto.subtle.importKey(
    'spki', spki, { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt'],
  )
  return { publicKey, publicKeyId: chosen.publicKeyId }
}

async function sha256Base64(data: Uint8Array): Promise<string> {
  const digest = await window.crypto.subtle.digest('SHA-256', data as BufferSource)
  return arrayBufferToBase64(digest)
}

/**
 * AES-256-CBC with PKCS#7 padding, keyed by the session key. Web Crypto's
 * AES-CBC already applies PKCS#7, and the IV travels in the session-open call
 * rather than being prefixed to the ciphertext — unlike the AES-GCM blobs
 * stored elsewhere in this app, where it is.
 */
async function encryptInvoice(
  xml: string,
  key: CryptoKey,
  iv: Uint8Array,
): Promise<{ plaintext: Uint8Array; ciphertext: Uint8Array }> {
  const plaintext = new TextEncoder().encode(xml)
  const encrypted = await window.crypto.subtle.encrypt(
    { name: 'AES-CBC', iv: iv as BufferSource },
    key,
    plaintext as BufferSource,
  )
  return { plaintext, ciphertext: new Uint8Array(encrypted) }
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, ms))
}

/**
 * Send one invoice and wait for KSeF's verdict.
 *
 * Opens a session per invoice: acceptance is a one-at-a-time human action here,
 * so there is nothing to batch, and a short-lived session cannot leak.
 */
export async function sendInvoiceToKsef(
  accessToken: string,
  xml: string,
  onProgress?: (message: string) => void,
): Promise<SendResult> {
  const progress = onProgress ?? (() => {})

  progress('Pobieranie klucza szyfrującego KSeF...')
  const { publicKey, publicKeyId } = await fetchEncryptionKey(accessToken)

  const sessionKey = await window.crypto.subtle.generateKey(
    { name: 'AES-CBC', length: 256 }, true, ['encrypt'],
  )
  const iv = window.crypto.getRandomValues(new Uint8Array(16))
  const rawKey = await window.crypto.subtle.exportKey('raw', sessionKey)
  const wrappedKey = await window.crypto.subtle.encrypt({ name: 'RSA-OAEP' }, publicKey, rawKey)

  progress('Otwieranie sesji KSeF...')
  const session = await ksefJson('/sessions/online', accessToken, {
    formCode: { systemCode: 'FA (3)', schemaVersion: '1-0E', value: 'FA' },
    encryption: {
      encryptedSymmetricKey: arrayBufferToBase64(wrappedKey),
      initializationVector: arrayBufferToBase64(iv.buffer as ArrayBuffer),
      publicKeyId,
    },
  })
  const sessionRef: string = session.referenceNumber

  try {
    progress('Wysyłanie faktury...')
    const { plaintext, ciphertext } = await encryptInvoice(xml, sessionKey, iv)
    const submission = await ksefJson(`/sessions/online/${sessionRef}/invoices`, accessToken, {
      invoiceHash: await sha256Base64(plaintext),
      invoiceSize: plaintext.byteLength,
      encryptedInvoiceHash: await sha256Base64(ciphertext),
      encryptedInvoiceSize: ciphertext.byteLength,
      encryptedInvoiceContent: arrayBufferToBase64(ciphertext.buffer as ArrayBuffer),
    })
    const invoiceRef: string = submission.referenceNumber

    progress('Oczekiwanie na weryfikację przez KSeF...')
    for (let attempt = 0; attempt < POLL_ATTEMPTS; attempt++) {
      await sleep(POLL_INTERVAL_MS)
      const state = await ksefJson(
        `/sessions/${sessionRef}/invoices/${invoiceRef}`, accessToken,
      )
      const code: number = state.status?.code ?? 0
      if (code === STATUS_IN_PROGRESS) continue

      if (code !== STATUS_SUCCESS) {
        // The details carry the actual schema or semantic complaint; without
        // them the description alone ("Błąd weryfikacji semantyki") says nothing
        // about which field is wrong.
        throw new KsefSendError(
          state.status?.description ?? `KSeF odrzucił fakturę (kod ${code})`,
          code,
          state.status?.details ?? [],
        )
      }

      return {
        ksefNumber: state.ksefNumber,
        invoiceNumber: state.invoiceNumber,
        acquisitionDate: state.acquisitionDate,
        upoDownloadUrl: state.upoDownloadUrl,
        sessionReference: sessionRef,
      }
    }

    throw new KsefSendError(
      'KSeF nie zwrócił wyniku weryfikacji w oczekiwanym czasie. '
      + `Sprawdź sesję ${sessionRef} przed ponowną wysyłką — faktura mogła zostać przyjęta.`,
      0,
    )
  } finally {
    // Closing asks KSeF to build the collective UPO. Best-effort: the invoice is
    // already accepted or rejected by this point, and failing to close must not
    // turn a successful send into a reported failure.
    try {
      await apiFetch(`/api/ksef/sessions/online/${sessionRef}/close`, {
        method: 'POST',
        headers: ksefHeaders(accessToken),
      })
    } catch {
      /* ignored deliberately — see above */
    }
  }
}
