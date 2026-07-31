/**
 * Cross-language contract for the signed-request scheme.
 *
 * The browser signs with Web Crypto and the backend verifies with Python's
 * `cryptography`. Nothing else in either test suite would notice if the two
 * drifted apart — they only ever check themselves. RSASSA-PKCS1-v1_5 is
 * deterministic, so a fixed key over a fixed message has exactly one correct
 * signature, and it is pinned here.
 *
 * The expected value was produced by the Python side:
 *
 *   msg = f"POST\n/api/users/me/wrapped-key\n1700000000\n{sha256(body).hexdigest()}"
 *   base64(key.sign(msg, padding.PKCS1v15(), hashes.SHA256()))
 *
 * If this test fails, the browser and the server no longer agree on what a
 * request signature means, and every authenticated call will 401.
 */
import { beforeAll, describe, expect, it } from 'vitest'

import { sha256Hex, signRequest } from './crypto'

// Node exposes Web Crypto as globalThis.crypto — the same implementation the
// browser uses. Reaching for it this way avoids a node: import, which would drag
// @types/node into a build that otherwise has no business knowing about Node.
const webcrypto = globalThis.crypto

const PRIVATE_KEY_PKCS8 = `-----BEGIN PRIVATE KEY-----
MIIEvwIBADANBgkqhkiG9w0BAQEFAASCBKkwggSlAgEAAoIBAQDh0M3RiwABnsKI
f94Q+ruRHeNs1mpLrwPX7MNOWxS4zi7235XqYZyVDUiQ7Sx02AovbZlF49fNyvlB
OFxIHHMmyHk7hzgMP0HXRNc7YzxZ9B1jJ/he1I+pSrngoPGaKezGMMKZclqbXdcm
KaCnoskLAxk8/1X9Tl0Zil8vrEmlrwkW9vRZtxwyjfVrHHStOVoypQ3uH8uo+bRb
QgwPuJYyTo+YbBf0cuaHMDNr7Um3L3JJrARuRrXPMhJ3bSAqw+/lz9qV44YPzgI4
JiXMR1PmX1jMhHud4FHc62j4L6UCP+yaNxlqP2MkcH8atfh12euDIRbjp5P4a+rC
31dnp7nVAgMBAAECggEAD7a4g9Lg4rv5/IatXNAd2kjSqSG4juC0a0OqCZtT81JB
uWMwqvk07Lhaat9ePxlDiC5fwpnKzCLKOowh+9CjALllmktcDpoeSk0bjyHmMrpG
iz5eTbcL8jNlgOiiN2CgfeApwoTPIk2i6aBu8gtlYxNJn9GC2dgoqVzUJ9yc2V8V
yTCn5X7Tn90lq8zvq0QpIeLWZYAfsqL9prm0x3V1mGg5G+pUEBwWFFjFYnHzRDZw
txQHr3u8f6v4dhs00igReHyzqTqcdcTnE8nc+eyQ+hcoxkQA28tfHpB2c104zOLQ
EXw8+h434sqImSfl3LNGQmNgR1e4bH+MkffXYF+7YQKBgQD8xiLT17gr0bzAguys
AfBh7sxnPgNhIEgRyEfOGJ5/4y9gLlsqAVs4ggSZP/LB9r5J49Kf3UL7alxxgz2L
8BpzDzDSKNxvvJ1Iu2/Rni1pO40pBgnzQt8waTPoyzO0LYQVQYEX7mV2uzpKS4cQ
oCbKcka/zGCGZGoQvU0z2X4p5QKBgQDkspbvlA78k6GotvqgYaWDQCvTfftl6pTS
ccg56hC83eGa504WwzrPJKRVer6CzYJ6sIWgNVLg2dkS0VhdVm04b4yVoqYMc7pR
boN8BOymZjeoIZjPYGiQEWvUuTnKmPj5Ua1OnsipeG26rcFqM2+oev673hrcR7G+
iwjtdTuRMQKBgQDOYuCw42OGs7tP3BZt4y9oZtgSO/n6ZacyjbrDNirD9LUL7Q2W
YIEgxFgI4MPPRy3bmt6wlLJKIW/VZvjrt2GBLJgKID7MJM6vQgtstaASWgNJyZp6
OtGM73jozHEs3jUIPfGvnoDNztUrMDvZgUnq5h+KHs95K6fGfyn3+c8fWQKBgQDZ
hwUJ3Epk9AdP8rtw0XAc52zIPYxh5D6p7JAGhhxliKaOMHSWMhw96xxkMdwDjnYN
PNndCNtMA+n1fCoQnaRFidSuf4ZxUaJm0jc+P3DY1WEbCtnOZmUOo4NtUsElc1td
ydKOdXlnuKSma58M5N/P4S1qhFgILilik9xqAJgoAQKBgQDPCGwLp4Cxds4shmT/
XCSaSffsiiYOPNUpJ+qTzBaEhvvdD5ra1EgYEPagt4das5R+ZwEexUjIZlCpBE66
TxtpqFFAXpKjN6+u4drlAO127w8vOYY7ZBTFvUOEZj2Zj4cBM6SW7T7s++RmYB65
spC8CQCDFUk9R+yxcYxI6Y8QWA==
-----END PRIVATE KEY-----`

const BODY = '{"wrapped_aes_key":"dGVzdA=="}'
const BODY_SHA256 = '950f8a0cb1caab61a641f79f10addf1c7a51c62f69f7d4fc73de361588964799'
const EXPECTED_SIGNATURE =
  'bt4/lrHJ3r416gRGBk+jTHNwoPlfPpQLmnDKOCNKWzYeZVf4/q5PswlcNkyBaUPnwVyCF4mx7WkRoJZhHpAV29NN' +
  'SxCC/XpOO7riKCrXD89HQVH7vRraI8FrflcI9kYVoeu/O7AcF9oSMzmsLdn50kszgWQl61GO3mTaIakK87hU10Dr' +
  '1eU/hZDdt0eA3GpMwM5I5U3cHnUJOTlf73KyoyqqSRgrPzTu+q9WWcwIMJgdMPifsr4/Vb3JQTrAkfi6Muaf9shQ' +
  '+FxEvVJ9RIO15Nq6Aob2AhlqY7pGsB6zpjQuOiukP4Ia5wbJ8V11uIJmbiGfjWAwB2g+xP18ebmVXA=='

function pemToDer(pem: string): Uint8Array {
  const b64 = pem.replace(/-----[^-]+-----/g, '').replace(/\s+/g, '')
  return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
}

describe('signed-request contract with the Python backend', () => {
  let privateKey: CryptoKey

  beforeAll(async () => {
    // crypto.ts reaches for window.crypto; under vitest's node environment there
    // is no window, so point it at Node's Web Crypto — the same implementation.
    if (typeof globalThis.window === 'undefined') {
      ;(globalThis as unknown as { window: unknown }).window = { crypto: webcrypto }
    }
    privateKey = await webcrypto.subtle.importKey(
      'pkcs8',
      pemToDer(PRIVATE_KEY_PKCS8) as BufferSource,
      { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' },
      false,
      ['sign'],
    )
  })

  it('hashes bodies the way hashlib.sha256().hexdigest() does', async () => {
    expect(await sha256Hex(new TextEncoder().encode(BODY))).toBe(BODY_SHA256)
  })

  it('hashes an empty body to the well-known SHA-256 of nothing', async () => {
    expect(await sha256Hex(new Uint8Array())).toBe(
      'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    )
  })

  it('produces the exact signature the backend expects', async () => {
    const signature = await signRequest(
      privateKey,
      'POST',
      '/api/users/me/wrapped-key',
      1700000000,
      new TextEncoder().encode(BODY),
    )
    expect(signature).toBe(EXPECTED_SIGNATURE)
  })

  it('signs a different body differently', async () => {
    const other = await signRequest(
      privateKey,
      'POST',
      '/api/users/me/wrapped-key',
      1700000000,
      new TextEncoder().encode('{"wrapped_aes_key":"b3RoZXI="}'),
    )
    expect(other).not.toBe(EXPECTED_SIGNATURE)
  })
})
