/**
 * The KSeF send contract.
 *
 * Everything here is a thing KSeF checks and rejects the whole invoice over, in
 * ways that are slow and awkward to debug against the live API: the session key
 * must be RSA-OAEP/SHA-256 wrapped, the IV exactly 16 bytes, the ciphertext
 * AES-256-CBC with the IV from session open (not prefixed to the ciphertext, as
 * this app's stored blobs are), and both hashes base64 SHA-256 rather than hex.
 *
 * The mock KSeF holds a private key, so the test unwraps the session key and
 * decrypts the payload exactly as the real server would.
 *
 * @vitest-environment jsdom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const apiFetch = vi.hoisted(() => vi.fn())
vi.mock('./api', () => ({ apiFetch }))

const { sendInvoiceToKsef, KsefSendError } = await import('./ksefSend')

const MF_CERT_B64 =
  'MIIDIzCCAgugAwIBAgIUDbxIIMeHMDadX9NTIPuDFap5PgAwDQYJKoZIhvcNAQELBQAwITEfMB0G' +
  'A1UEAwwWRmFrZSBNRiBFbmNyeXB0aW9uIEtleTAeFw0yNjA4MzAwMTAxMTdaFw0zNjA4MjcwMTAx' +
  'MTdaMCExHzAdBgNVBAMMFkZha2UgTUYgRW5jcnlwdGlvbiBLZXkwggEiMA0GCSqGSIb3DQEBAQUA' +
  'A4IBDwAwggEKAoIBAQCaNnKlF0D4YaMZDlNFVA4MNJ7Usmn+kZFgbHm6nDVSIhPIWlvwM3Iz38i5' +
  'XpQRA2JtUpjNUpTPRhRmPMqspj2/sbTnv4RDzvulpkj0F6JXo7UrKcPO0A6sDpYHv751U8/wpcyz' +
  'Irg6QS72VG+yS3L2YwhqHFeu3fsR2P1R0RhCLpc498uiWMKb/PK5haT6Aefq2NBGEg9K/4EwdkHp' +
  'DDQyGvk7sBlZCXlZCOVrLNUo5JKA/a0G9kIaRh+3YhVkZepPnJiAl57KQ4i3T2eyK+dYyN4glC/b' +
  'RwdzdyHRg12EI4P0sIxk0jaFAhUCTAerBz+YddegFh8rtY5N92gtTFxxAgMBAAGjUzBRMB0GA1Ud' +
  'DgQWBBRACmvxP6Du6FLBo5onizLyeu7xJTAfBgNVHSMEGDAWgBRACmvxP6Du6FLBo5onizLyeu7x' +
  'JTAPBgNVHRMBAf8EBTADAQH/MA0GCSqGSIb3DQEBCwUAA4IBAQAEatIVhOSppiAGAPPXnokzRgQu' +
  'Dh/FBMMcPV25icVR0/1YL2CO55yElnEWqB2ClIgkaYUV3sc5RHITGPet1afOdO1/cArGp/ZfqdDn' +
  'KVSLdbOan5MWvOty5JLMWi7/WBndFe7hv1RbbMqswTuuKkgTRpeMf4oG/fOp/cafutkX2gH+GSV3' +
  'Aw6gFuo0IXPvBrJ+t6uzKYMDYUyXotqnvWu0gyF+F3CsAjgN6tQLQ0ZTK2soWB7gMcYhrI0GN2UB' +
  'y58Tz3HeyIPGFtWdlRQzbjBqoldo7LQCbYA3MwAjLmFTtV+motyr06XJ9kWELjkePLSlYJenvRex' +
  '6yvZaLO+WBfq'

const MF_KEY_B64 =
  'MIIEvAIBADANBgkqhkiG9w0BAQEFAASCBKYwggSiAgEAAoIBAQCaNnKlF0D4YaMZDlNFVA4MNJ7U' +
  'smn+kZFgbHm6nDVSIhPIWlvwM3Iz38i5XpQRA2JtUpjNUpTPRhRmPMqspj2/sbTnv4RDzvulpkj0' +
  'F6JXo7UrKcPO0A6sDpYHv751U8/wpcyzIrg6QS72VG+yS3L2YwhqHFeu3fsR2P1R0RhCLpc498ui' +
  'WMKb/PK5haT6Aefq2NBGEg9K/4EwdkHpDDQyGvk7sBlZCXlZCOVrLNUo5JKA/a0G9kIaRh+3YhVk' +
  'ZepPnJiAl57KQ4i3T2eyK+dYyN4glC/bRwdzdyHRg12EI4P0sIxk0jaFAhUCTAerBz+YddegFh8r' +
  'tY5N92gtTFxxAgMBAAECggEACXtOijsHSh5Ktmgsk4crA/IaT+6WWMofe6O/ykr/dkjVGY0AuSCY' +
  'pXrdbxRTG0avfxREg99Pef0PlQeo2HuyMT6eZl9epQKtc05pjuSDHUtaAMjlGqqtNEQDUn+mGLWq' +
  'A9xV3S/FzwMh/ZBMe9RqwZ5uLoQGmiBY5wyF6sll6e+1+CU1i8DH47ElxrtgZsrkZZRTzhzLlh1M' +
  'Bbh0h2dG66SivUmpPys8z7TXBsbZth5nYGgHnsSB0gFOBNUJispMkfWzqWunaftnWEerSVfsYQNY' +
  '97N8yhWWcX+DlGzn4dg2RB+soTsuSGFCggoWLRqdfLy5XwMwb8JPHfZpmrYjxwKBgQDMZoszWz+Q' +
  'Cly8w6fCkdwkJdMbdNRVtFkQixxundZXJAYpXNWCcvmjaTH4tECHzeRN1uHCRa35XrJDY13S9hd5' +
  'j5Rxr1LKU9sokIHhR6jmRruz2QWvojE2Jy24XM9OhgTwAn9r+kymlK+IHFjZKVNFtAsfG8Skylpz' +
  'iH66IhiqbwKBgQDBJH7ZFQvxMlupkEUtlec83MTQ9zHdG7llPatBwJC5g6SHEX6oQOmvscqd1TQg' +
  'DzuC+BmQjZ+J+o+iYPk2h5odgemd9oKPrlvW0RD1oIgq+Tped69AfxKrxvf9zkB5rYYYa2noWwg2' +
  'vJrrekIS9CLtk5dohAdO7ZYBkFtzfdxXHwKBgHeXs/B7fig/99y2OYy9HOnFe8w/whDXMZldW2hZ' +
  'T1SzDivbVk06ClgTL5rNlEghLmhgxryNWmpifrixBe9t73Q/juIpa65X/A2y51sxO2BomGB1JT+L' +
  'DXIa4ERTgTP3dCIdxAIgdAKvUji4JUACTueknTE5ZQfqIZwhi8xKMNZfAoGAVgx6byDPV0BGUj8y' +
  'cuLMSPNaxHa9QnMtoAtfl0XBtMUPshV7Rl7VPi+Jw9PPC1F+BBWg3iQaphB5mbB2l3LGmMreWEAR' +
  'Xw4hYI14btZ8lBjBhoDwFV4H5XwZ1HvlgdBrY8nHP3v/JtPUeYDYmzUlso8E782Sq/lx0XSNKeEz' +
  'H6UCgYAZLgZxYVT6eWgairHPVeU/EjhVQLF7RY//+4Nu4omnk9Deu/3ulMzBxwHIjn07AJ9U1uuW' +
  'xvdA6HPars0BolrkbuVS+edX0wvcI+ULVXBvX+JZZAZDrvJhP/Tt8ysHh0NfZPfPsC/myy28hvHP' +
  'Rs9VCgWeSh/UFUROhJNoCE0aEA=='

const XML = '<?xml version="1.0"?><Faktura><Fa><P_2>FV 8/2026</P_2></Fa></Faktura>'

/**
 * Drive the polling sleeps rather than waiting them out — otherwise every case
 * costs a real 2s poll interval. Settles synchronously so a rejection is never
 * momentarily unhandled.
 */
async function run<T>(fn: () => Promise<T>): Promise<T> {
  const settled = fn().then(v => () => v, e => () => { throw e })
  let done = false
  void settled.then(() => { done = true })
  // Advance repeatedly rather than once: the sleep is scheduled only after
  // several crypto awaits, so a single flush would fire before it exists.
  for (let i = 0; i < 200 && !done; i++) {
    await vi.advanceTimersByTimeAsync(2000)
  }
  return (await settled)()
}
const SESSION_REF = '20260830-SO-TEST-01'
const INVOICE_REF = '20260830-EE-TEST-01'

function b64ToBytes(b64: string): Uint8Array {
  return Uint8Array.from(atob(b64), c => c.charCodeAt(0))
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status })
}

/** Request bodies the code sent, keyed by path. */
let captured: Record<string, any>

/** Terminal status the fake KSeF reports for the submitted invoice. */
let invoiceStatus: Record<string, unknown>

beforeEach(() => {
  vi.useFakeTimers()
  captured = {}
  invoiceStatus = {
    status: { code: 200, description: 'Sukces' },
    ksefNumber: '9910439312-20260830-ABCDEF-01',
    invoiceNumber: 'FV 8/2026',
    upoDownloadUrl: 'https://example.invalid/upo.xml',
  }

  apiFetch.mockImplementation((path: string, init: RequestInit = {}) => {
    if (init.body) captured[path] = JSON.parse(init.body as string)

    if (path.endsWith('/security/public-key-certificates')) {
      return Promise.resolve(json([
        { certificate: MF_CERT_B64, publicKeyId: 'key-id-1', usage: ['SymmetricKeyEncryption'], validFrom: '2026-01-01' },
        { certificate: MF_CERT_B64, publicKeyId: 'other', usage: ['SomethingElse'], validFrom: '2030-01-01' },
      ]))
    }
    if (path.endsWith('/sessions/online')) {
      return Promise.resolve(json({ referenceNumber: SESSION_REF, validUntil: '2026-08-30T12:00:00Z' }))
    }
    if (path.includes('/invoices') && init.method === 'POST') {
      return Promise.resolve(json({ referenceNumber: INVOICE_REF }))
    }
    if (path.includes(`/sessions/${SESSION_REF}/invoices/${INVOICE_REF}`)) {
      return Promise.resolve(json(invoiceStatus))
    }
    if (path.endsWith('/close')) return Promise.resolve(json({ ok: true }))
    return Promise.resolve(json({}, 404))
  })
})

/** Decrypt what was sent, using the private key belonging to the mock's cert. */
async function decryptSubmission(): Promise<string> {
  const open = captured[`/api/ksef/sessions/online`]
  const submit = captured[`/api/ksef/sessions/online/${SESSION_REF}/invoices`]

  const privateKey = await crypto.subtle.importKey(
    'pkcs8', b64ToBytes(MF_KEY_B64) as BufferSource,
    { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['decrypt'],
  )
  const rawKey = await crypto.subtle.decrypt(
    { name: 'RSA-OAEP' }, privateKey, b64ToBytes(open.encryption.encryptedSymmetricKey) as BufferSource,
  )
  const sessionKey = await crypto.subtle.importKey(
    'raw', rawKey, { name: 'AES-CBC' }, false, ['decrypt'],
  )
  const plaintext = await crypto.subtle.decrypt(
    { name: 'AES-CBC', iv: b64ToBytes(open.encryption.initializationVector) as BufferSource },
    sessionKey,
    b64ToBytes(submit.encryptedInvoiceContent) as BufferSource,
  )
  return new TextDecoder().decode(plaintext)
}

afterEach(() => {
  vi.useRealTimers()
})

describe('sendInvoiceToKsef', () => {
  it('returns the KSeF number and UPO link on success', async () => {
    const result = await run(() => sendInvoiceToKsef('token', XML))
    expect(result.ksefNumber).toBe('9910439312-20260830-ABCDEF-01')
    expect(result.upoDownloadUrl).toBe('https://example.invalid/upo.xml')
    expect(result.sessionReference).toBe(SESSION_REF)
  })

  it('encrypts the invoice so KSeF can decrypt it back byte for byte', async () => {
    await run(() => sendInvoiceToKsef('token', XML))
    expect(await decryptSubmission()).toBe(XML)
  })

  it('sends a 32-byte session key and a 16-byte IV', async () => {
    await run(() => sendInvoiceToKsef('token', XML))
    const { encryption } = captured['/api/ksef/sessions/online']
    expect(b64ToBytes(encryption.initializationVector)).toHaveLength(16)

    const privateKey = await crypto.subtle.importKey(
      'pkcs8', b64ToBytes(MF_KEY_B64) as BufferSource,
      { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['decrypt'],
    )
    const raw = await crypto.subtle.decrypt(
      { name: 'RSA-OAEP' }, privateKey, b64ToBytes(encryption.encryptedSymmetricKey) as BufferSource,
    )
    expect(raw.byteLength).toBe(32)
  })

  it('picks the SymmetricKeyEncryption certificate, not merely the newest', async () => {
    await run(() => sendInvoiceToKsef('token', XML))
    expect(captured['/api/ksef/sessions/online'].encryption.publicKeyId).toBe('key-id-1')
  })

  it('reports hashes as base64 SHA-256 over the right bytes', async () => {
    await run(() => sendInvoiceToKsef('token', XML))
    const submit = captured[`/api/ksef/sessions/online/${SESSION_REF}/invoices`]

    const plaintext = new TextEncoder().encode(XML)
    const expected = btoa(String.fromCharCode(
      ...new Uint8Array(await crypto.subtle.digest('SHA-256', plaintext as BufferSource)),
    ))
    expect(submit.invoiceHash).toBe(expected)
    expect(submit.invoiceSize).toBe(plaintext.byteLength)

    const ct = b64ToBytes(submit.encryptedInvoiceContent)
    const expectedCt = btoa(String.fromCharCode(
      ...new Uint8Array(await crypto.subtle.digest('SHA-256', ct as BufferSource)),
    ))
    expect(submit.encryptedInvoiceHash).toBe(expectedCt)
    expect(submit.encryptedInvoiceSize).toBe(ct.byteLength)
  })

  it('declares the FA(3) form code', async () => {
    await run(() => sendInvoiceToKsef('token', XML))
    expect(captured['/api/ksef/sessions/online'].formCode).toEqual({
      systemCode: 'FA (3)', schemaVersion: '1-0E', value: 'FA',
    })
  })

  it('surfaces the validation details when KSeF rejects the invoice', async () => {
    invoiceStatus = {
      status: {
        code: 450,
        description: 'Błąd weryfikacji semantyki dokumentu faktury',
        details: ["The element 'Podmiot2' has incomplete content."],
      },
    }
    // The description alone names no field; the details are the whole point.
    await expect(run(() => sendInvoiceToKsef('token', XML))).rejects.toThrow(/semantyki/)
    await run(() => sendInvoiceToKsef('token', XML)).catch((e: unknown) => {
      expect(e).toBeInstanceOf(KsefSendError)
      expect((e as InstanceType<typeof KsefSendError>).details[0]).toMatch(/Podmiot2/)
    })
  })

  it('closes the session even when the invoice is rejected', async () => {
    invoiceStatus = { status: { code: 450, description: 'odrzucona', details: [] } }
    await run(() => sendInvoiceToKsef('token', XML)).catch(() => {})
    const closed = apiFetch.mock.calls.some((call: any[]) => String(call[0]).endsWith('/close'))
    expect(closed).toBe(true)
  })

  it('does not report failure when only the session close fails', async () => {
    const inner = apiFetch.getMockImplementation()!
    apiFetch.mockImplementation((path: string, init: RequestInit = {}) =>
      path.endsWith('/close') ? Promise.reject(new Error('network')) : inner(path, init))

    const result = await run(() => sendInvoiceToKsef('token', XML))
    expect(result.ksefNumber).toBeTruthy()
  })
})
