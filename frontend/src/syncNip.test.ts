/**
 * One identity can hold several NIPs, for example a JDG and a spółka on one
 * certificate. Each invoice is stored under the NIP it was synced for. A sync
 * takes minutes, and it used to read the active NIP afresh for every invoice it
 * stored. A switch of NIP during the sync then filed the rest of the invoices
 * under the other company.
 *
 * These tests check that a sync keeps its NIP, and that a list fetched for the
 * NIP the user left does not replace the list of the NIP they switched to.
 *
 * @vitest-environment jsdom
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const NIP_A = '1111111111'
const NIP_B = '2222222222'
const OUTSIDER = '9999999999'

// --- A fake backend: invoices keyed by "nip/ref". ---

interface Row { encrypted_blob: string; ignored: boolean; paid: boolean }
const rows = new Map<string, Row>()
const writes: string[] = []

const apiFetch = vi.hoisted(() => vi.fn())
vi.mock('./api', () => ({ apiFetch }))

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status })
}

apiFetch.mockImplementation(async (path: string, init: RequestInit = {}) => {
  const method = init.method ?? 'GET'
  const url = new URL(path, 'http://x')
  const [, , , nip, ...refParts] = url.pathname.split('/')
  const ref = decodeURIComponent(refParts.join('/'))
  const key = `${nip}/${ref}`
  if (method === 'GET') {
    const list = [...rows].filter(([k]) => k.startsWith(`${nip}/`)).map(([k, r], id) => ({
      id, ksef_ref: k.slice(nip!.length + 1), created_at: '', updated_at: '', ...r,
    }))
    return json(list)
  }
  writes.push(`${method} ${key}`)
  if (method === 'PUT') {
    const { encrypted_blob } = JSON.parse(init.body as string)
    const old = rows.get(key)
    rows.set(key, { encrypted_blob, ignored: old?.ignored ?? false, paid: old?.paid ?? false })
    return json({})
  }
  throw new Error(`unexpected ${method}`)
})

// --- A fake KSeF. The "XML" is the parsed invoice as JSON. ---

const ksef = vi.hoisted(() => ({
  queryKsefInvoices: vi.fn(),
  downloadKsefInvoice: vi.fn(),
  ksefTokenFor: vi.fn(async () => 'token'),
  DEFAULT_SUBJECT_TYPES: ['Subject1', 'Subject2'],
}))
vi.mock('./ksef', () => ksef)
// The sync watermark lives in localStorage, which this test does not need.
vi.mock('./stores/entities', () => ({
  useEntitiesStore: () => ({ getNipLastSyncedAt: () => undefined, advanceNipLastSyncedAt: () => {} }),
}))
vi.mock('./invoiceParser', () => ({
  parseInvoiceXml: (xml: string, ref: string) => ({ ...JSON.parse(xml), ksef_ref: ref }),
}))

const { useAuthStore } = await import('./stores/auth')
const { useInvoicesStore } = await import('./stores/invoices')
const { encryptBlob, arrayBufferToBase64 } = await import('./crypto')

function invoice(seller: string, buyer: string) {
  return {
    invoice_number: `FV ${seller}->${buyer}`,
    seller_name: 'S', seller_nip: seller, buyer_name: 'B', buyer_nip: buyer,
    issue_date: '2026-11-01', net_amount: '100.00', vat_amount: '23.00',
    gross_amount: '123.00', currency: 'PLN',
  }
}

async function seed(nip: string, ref: string, data: object) {
  const auth = useAuthStore()
  const enc = await encryptBlob(auth.aesKey!, new TextEncoder().encode(JSON.stringify(data)).buffer as ArrayBuffer)
  rows.set(`${nip}/${ref}`, { encrypted_blob: arrayBufferToBase64(enc), ignored: false, paid: false })
}

beforeEach(async () => {
  rows.clear()
  writes.length = 0
  vi.clearAllMocks()
  setActivePinia(createPinia())
  const auth = useAuthStore()
  auth.aesKey = await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt'])
  auth.knownNips = [NIP_A, NIP_B]
  auth.activeNip = NIP_A
})

describe('sync', () => {
  it('stores every invoice under the NIP it started for, even after a switch', async () => {
    const auth = useAuthStore()
    const store = useInvoicesStore()
    ksef.queryKsefInvoices.mockResolvedValue([{ ksefNumber: 'REF-1', seller: { nip: OUTSIDER } }])
    ksef.downloadKsefInvoice.mockImplementation(async () => {
      // The user clicks the other company while the download runs.
      auth.activeNip = NIP_B
      return JSON.stringify(invoice(OUTSIDER, NIP_A))
    })

    await store.syncFromKsef(NIP_A, 'token-a', {})

    expect(writes).toEqual([`PUT ${NIP_A}/REF-1`])
    expect(rows.has(`${NIP_B}/REF-1`)).toBe(false)
  })

  it('does not show a list fetched for the NIP the user left', async () => {
    const store = useInvoicesStore()
    const auth = useAuthStore()
    await seed(NIP_A, 'A-1', invoice(OUTSIDER, NIP_A))
    await seed(NIP_B, 'B-1', invoice(OUTSIDER, NIP_B))

    const slow = store.fetchInvoices()   // for A
    auth.activeNip = NIP_B
    const fast = store.fetchInvoices()   // for B
    await Promise.all([fast, slow])

    expect(store.decryptedInvoices.map(i => i.ksef_ref)).toEqual(['B-1'])
  })
})
