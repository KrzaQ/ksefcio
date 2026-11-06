import { apiFetch } from './api'
import { useAuthStore } from './stores/auth'
import { signDigest, base64ToArrayBuffer } from './crypto'

// KSeF enforces two limits, and only one of them is worth code here:
//
//   8 requests/second  — a burst problem, fixed by spacing requests out.
//   20 requests/hour   — a budget problem on invoices/query/metadata, fixed by
//                        making fewer requests (see syncFromKsef), not by
//                        retrying. Retrying spends the very thing that ran out.
//
// So: pace, and let a 429 surface with KSeF's own message, which already says
// how long to wait.
const MIN_REQUEST_INTERVAL_MS = 150

let lastRequestAt = 0

async function ksefFetch(path: string, init: RequestInit): Promise<Response> {
  const wait = lastRequestAt + MIN_REQUEST_INTERVAL_MS - Date.now()
  if (wait > 0) await new Promise(resolve => setTimeout(resolve, wait))
  lastRequestAt = Date.now()
  return apiFetch(path, init)
}

export interface KsefInvoiceHeader {
  ksefNumber: string
  invoiceNumber: string
  issueDate: string
  seller: { nip: string; name?: string }
  buyer: { name?: string }
  netAmount: number
  grossAmount: number
  vatAmount: number
  currency: string
}

/**
 * Add months to a date, clamping to the last day of the target month.
 * Plain setMonth() overflows into the next month (2026-01-31 + 3 → 2026-05-01),
 * which pushes the chunk past the API's 3-month limit.
 */
function addMonths(date: Date, months: number): Date {
  const day = date.getDate()
  const result = new Date(date)
  result.setDate(1)
  result.setMonth(result.getMonth() + months)
  const lastDayOfMonth = new Date(result.getFullYear(), result.getMonth() + 1, 0).getDate()
  result.setDate(Math.min(day, lastDayOfMonth))
  return result
}

/** Split a date range into chunks of at most 3 months (KSeF API limit). */
function* threeMonthChunks(from: Date, to: Date): Generator<[string, string]> {
  let cursor = new Date(from)
  while (cursor < to) {
    const chunkEnd = addMonths(cursor, 3)
    if (chunkEnd > to) chunkEnd.setTime(to.getTime())
    yield [cursor.toISOString(), chunkEnd.toISOString()]
    cursor = new Date(chunkEnd)
  }
}

/**
 * KSeF subject types, from the querying entity's point of view:
 *   Subject1 — we are the seller (invoices we issued: receivables)
 *   Subject2 — we are the buyer  (invoices we received: payables)
 *   Subject3 — we are a third party named on someone else's invoice
 */
export type KsefSubjectType = 'Subject1' | 'Subject2' | 'Subject3'

export const DEFAULT_SUBJECT_TYPES: KsefSubjectType[] = ['Subject1', 'Subject2']

export async function queryKsefInvoices(
  accessToken: string,
  dateFrom: Date,
  dateTo: Date,
  subjectTypes: KsefSubjectType[] = DEFAULT_SUBJECT_TYPES,
): Promise<KsefInvoiceHeader[]> {
  // An invoice can legitimately match more than one subject type (self-invoicing,
  // or a third party that is also the buyer). Dedupe by KSeF number so it is
  // stored once — the stored role is derived from the NIPs, not from which query
  // surfaced it, so it does not matter which pass wins.
  const byKsefNumber = new Map<string, KsefInvoiceHeader>()
  const pageSize = 250

  for (const subjectType of subjectTypes) {
    for (const [chunkFrom, chunkTo] of threeMonthChunks(dateFrom, dateTo)) {
      let pageOffset = 0

      while (true) {
        const res = await ksefFetch(
          `/api/ksef/invoices/query/metadata?pageSize=${pageSize}&pageOffset=${pageOffset}&sortOrder=Desc`,
          {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'Authorization': `Bearer ${accessToken}`,
            },
            body: JSON.stringify({
              subjectType,
              dateRange: {
                dateType: 'Invoicing',
                from: chunkFrom,
                to: chunkTo,
              },
            }),
          },
        )
        if (!res.ok) {
          const text = await res.text()
          throw new Error(`KSeF query failed (${subjectType}): HTTP ${res.status} — ${text}`)
        }

        const data = await res.json()
        const items: any[] = data.invoices ?? []
        for (const item of items) {
          if (byKsefNumber.has(item.ksefNumber)) continue
          byKsefNumber.set(item.ksefNumber, {
            ksefNumber: item.ksefNumber,
            invoiceNumber: item.invoiceNumber,
            issueDate: item.issueDate,
            seller: item.seller,
            buyer: item.buyer,
            netAmount: item.netAmount,
            grossAmount: item.grossAmount,
            vatAmount: item.vatAmount,
            currency: item.currency,
          })
        }

        if (!data.hasMore) break
        pageOffset++
      }
    }
  }

  return [...byKsefNumber.values()]
}

export async function downloadKsefInvoice(
  ksefRef: string,
  accessToken: string,
): Promise<string> {
  const res = await ksefFetch(`/api/ksef/invoices/ksef/${ksefRef}`, {
    headers: {
      'Accept': 'application/xml',
      'Authorization': `Bearer ${accessToken}`,
    },
  })
  if (!res.ok) {
    const text = await res.text()
    throw new Error(`KSeF download failed for ${ksefRef}: HTTP ${res.status} — ${text}`)
  }
  return res.text()
}

export async function authenticateKsef(nip: string): Promise<{ accessToken: string; refreshToken: string }> {
  const auth = useAuthStore()
  if (!auth.signingKey) throw new Error('Not authenticated')

  const prepareRes = await apiFetch('/api/ksef/auth/prepare', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ nip }),
  })
  if (!prepareRes.ok) {
    const body = await prepareRes.text()
    throw new Error(`KSeF prepare failed: HTTP ${prepareRes.status} — ${body}`)
  }

  const { request_id, signed_info_b64 } = await prepareRes.json()
  const signatureValue = await signDigest(auth.signingKey, base64ToArrayBuffer(signed_info_b64))
  const finalizeRes = await apiFetch('/api/ksef/auth/finalize', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ request_id, signature_value_b64: signatureValue }),
  })
  if (!finalizeRes.ok) {
    const body = await finalizeRes.text()
    throw new Error(`KSeF finalize failed: HTTP ${finalizeRes.status} — ${body}`)
  }

  const tokens = await finalizeRes.json()
  return { accessToken: tokens.access_token, refreshToken: tokens.refresh_token }
}

/**
 * Open a fresh KSeF session for this NIP and remember its token.
 *
 * A sync always calls this, so that it does not run on a token that may have
 * expired since the last sync.
 */
export async function openKsefSession(nip: string): Promise<string> {
  const { accessToken } = await authenticateKsef(nip)
  useAuthStore().ksefTokens[nip] = accessToken
  return accessToken
}

/** The KSeF token for this NIP. Opens a session only when there is none. */
export async function ksefTokenFor(nip: string): Promise<string> {
  return useAuthStore().ksefTokens[nip] ?? openKsefSession(nip)
}
