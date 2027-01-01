import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { apiFetch } from '../api'
import { useAuthStore } from './auth'
import { useEntitiesStore } from './entities'
import { decryptBlob, encryptBlob, arrayBufferToBase64, base64ToArrayBuffer } from '../crypto'
import {
  ksefTokenFor,
  queryKsefInvoices,
  downloadKsefInvoice,
  DEFAULT_SUBJECT_TYPES,
  type KsefSubjectType,
} from '../ksef'
import { parseInvoiceXml } from '../invoiceParser'

/** Days of re-checked overlap when resuming a sync, for late-arriving invoices. */
const SYNC_OVERLAP_DAYS = 7

export interface SyncOptions {
  /** Defaults to resuming from the last sync, or 12 months back on the first. */
  dateFrom?: Date
  /** Defaults to now. */
  dateTo?: Date
  /** Defaults to issued + received. */
  subjectTypes?: KsefSubjectType[]
}

/**
 * Which window to ask KSeF about.
 *
 * KSeF allows only 20 metadata queries per hour, and the sweep costs one request
 * per 3-month chunk per subject type — so a 12-month sweep of both directions
 * burns 8 of those 20, and a few repeat syncs lock you out for the rest of the
 * hour. After the first sync there is no reason to re-ask about months already
 * seen: resume from the last one, less a week of overlap for invoices that land
 * late. An explicit range always wins, so a full re-sweep stays available.
 */
export function resolveSyncWindow(
  opts: SyncOptions,
  lastSyncedAt: string | undefined,
  now: Date,
): { dateFrom: Date; dateTo: Date } {
  const dateTo = opts.dateTo ?? now
  if (opts.dateFrom) return { dateFrom: opts.dateFrom, dateTo }

  if (lastSyncedAt) {
    const resume = new Date(lastSyncedAt)
    if (!isNaN(resume.getTime())) {
      resume.setDate(resume.getDate() - SYNC_OVERLAP_DAYS)
      // A watermark ahead of dateTo (clock skew, or an explicit earlier dateTo)
      // would produce an inverted range that KSeF rejects.
      if (resume < dateTo) return { dateFrom: resume, dateTo }
    }
  }

  const yearBack = new Date(dateTo)
  yearBack.setFullYear(yearBack.getFullYear() - 1)
  return { dateFrom: yearBack, dateTo }
}

export interface Invoice {
  id: number
  ksef_ref: string
  ignored: boolean
  paid: boolean
  encrypted_blob: string  // base64
  created_at: string
  updated_at: string
}

export interface LineItem {
  description: string
  unit?: string
  quantity?: string
  unit_price?: string
  net_amount: string
  vat_rate?: string
}

export interface InvoiceData {
  ksef_ref: string
  invoice_number: string
  seller_name: string
  seller_nip: string
  buyer_name: string
  buyer_nip: string
  //: The address as the invoice states it. Rendering these rather than a local
  //: contact record is what keeps a visualisation faithful to the document —
  //: and means a counterparty who moves does not retroactively alter old
  //: invoices, which is correct for a record of what was issued.
  seller_address_line1?: string
  seller_address_line2?: string
  seller_country?: string
  buyer_address_line1?: string
  buyer_address_line2?: string
  buyer_country?: string
  issue_date: string
  net_amount: string
  vat_amount: string
  gross_amount: string
  currency: string
  /** PLN for one unit of `currency`, as the lines state it. Lines that state
   *  different rates give all of them, separated by " / ". */
  exchange_rate?: string
  /** The VAT repeated in PLN on a foreign-currency invoice. Not part of vat_amount. */
  vat_amount_pln?: string
  payment_amount?: string
  due_date?: string
  bank_account?: string
  line_items?: LineItem[]
  invoice_type?: string              // 'VAT' | 'KOR' | 'KOR_ZAL' | 'KOR_ROZ' | 'ZAL' | 'ROZ' | 'UPR'
  corrects_ksef_ref?: string
  corrects_invoice_number?: string
  corrects_issue_date?: string
  correction_reason?: string
  xml?: string  // full FA XML from KSeF
}

/** Which side of the invoice the active NIP is on. */
export type InvoiceRole = 'seller' | 'buyer'

/**
 * Derived rather than stored, so it needs no migration of existing blobs and
 * self-corrects if an invoice is re-parsed. Anything not demonstrably ours-as-
 * seller counts as a payable: before outbound invoicing existed every stored
 * invoice was one, and an invoice with an unparseable buyer NIP must not
 * silently vanish from the payables list.
 */
export function deriveRole(data: InvoiceData, nip: string): InvoiceRole {
  return data.seller_nip?.trim() && data.seller_nip.trim() === nip ? 'seller' : 'buyer'
}

export interface DecryptedInvoice extends InvoiceData {
  id: number
  ignored: boolean
  paid: boolean
  role: InvoiceRole
  created_at: string
  updated_at: string
}

export interface EffectiveInvoice extends DecryptedInvoice {
  corrections: DecryptedInvoice[]
  has_corrections: boolean
  paid_mismatch: boolean
  ignored_mismatch: boolean
  is_orphan_correction: boolean
}

export const useInvoicesStore = defineStore('invoices', () => {
  const invoices = ref<Invoice[]>([])
  const decryptedInvoices = ref<DecryptedInvoice[]>([])
  const decryptError = ref<string | null>(null)
  const showIgnored = ref(false)
  const showPaid = ref(true)
  const loading = ref(false)
  /** Which direction the list shows: payables (received) or receivables (issued). */
  const direction = ref<InvoiceRole>('buyer')

  /**
   * Decrypt one NIP's raw rows. It takes the NIP and the key as arguments and
   * does not read them from the auth store, because the user can switch NIP
   * while this runs.
   */
  async function decryptRows(
    rows: Invoice[], nip: string, aesKey: CryptoKey,
  ): Promise<{ ok: DecryptedInvoice[]; failed: number }> {
    const results = await Promise.allSettled(
      rows.map(async (inv): Promise<DecryptedInvoice> => {
        const encrypted = base64ToArrayBuffer(inv.encrypted_blob)
        const plaintext = await decryptBlob(aesKey, encrypted)
        const stored: InvoiceData = JSON.parse(new TextDecoder().decode(plaintext))
        if (stored.xml && (
          !stored.bank_account
          || stored.payment_amount === undefined
          || stored.invoice_type === undefined
        )) {
          const reparsed = parseInvoiceXml(stored.xml, inv.ksef_ref)
          if (!stored.bank_account) stored.bank_account = reparsed.bank_account
          if (stored.payment_amount === undefined) stored.payment_amount = reparsed.payment_amount
          if (stored.invoice_type === undefined) {
            stored.invoice_type = reparsed.invoice_type
            stored.corrects_ksef_ref = reparsed.corrects_ksef_ref
            stored.corrects_invoice_number = reparsed.corrects_invoice_number
            stored.corrects_issue_date = reparsed.corrects_issue_date
            stored.correction_reason = reparsed.correction_reason
          }
        }
        const { xml: _xml, ...data } = stored
        return {
          ...data,
          // The row's key, not the copy in the blob: every update and delete
          // addresses the row by this key.
          ksef_ref: inv.ksef_ref,
          id: inv.id,
          ignored: inv.ignored,
          paid: inv.paid,
          role: deriveRole(stored, nip),
          created_at: inv.created_at,
          updated_at: inv.updated_at,
        }
      }),
    )

    const ok: DecryptedInvoice[] = []
    let failed = 0
    for (const r of results) {
      if (r.status === 'fulfilled') ok.push(r.value)
      else failed++
    }
    return { ok, failed }
  }

  const effectiveInvoices = computed<EffectiveInvoice[]>(() => {
    const all = decryptedInvoices.value
    const corrections: DecryptedInvoice[] = []
    const nonCorrections: DecryptedInvoice[] = []
    for (const inv of all) {
      if (inv.invoice_type?.startsWith('KOR')) corrections.push(inv)
      else nonCorrections.push(inv)
    }

    const byRef = new Map<string, DecryptedInvoice>()
    for (const inv of nonCorrections) byRef.set(inv.ksef_ref, inv)

    const parentToCorrections = new Map<string, DecryptedInvoice[]>()
    const orphans: DecryptedInvoice[] = []
    for (const kor of corrections) {
      const parent = kor.corrects_ksef_ref ? byRef.get(kor.corrects_ksef_ref) : undefined
      if (parent) {
        const list = parentToCorrections.get(parent.ksef_ref) ?? []
        list.push(kor)
        parentToCorrections.set(parent.ksef_ref, list)
      } else {
        orphans.push(kor)
      }
    }
    for (const list of parentToCorrections.values()) list.sort((a, b) => a.id - b.id)

    const result: EffectiveInvoice[] = []

    for (const parent of nonCorrections) {
      const kors = parentToCorrections.get(parent.ksef_ref) ?? []
      if (kors.length === 0) {
        result.push({
          ...parent,
          corrections: [],
          has_corrections: false,
          paid_mismatch: false,
          ignored_mismatch: false,
          is_orphan_correction: false,
        })
        continue
      }

      const parsed = (s?: string) => {
        const n = parseFloat(s ?? '')
        return isNaN(n) ? 0 : n
      }
      const net = parsed(parent.net_amount) + kors.reduce((s, k) => s + parsed(k.net_amount), 0)
      const vat = parsed(parent.vat_amount) + kors.reduce((s, k) => s + parsed(k.vat_amount), 0)
      const gross = parsed(parent.gross_amount) + kors.reduce((s, k) => s + parsed(k.gross_amount), 0)
      const paymentBase = parent.payment_amount !== undefined ? parsed(parent.payment_amount) : parsed(parent.gross_amount)
      const paymentDelta = kors.reduce((s, k) => s + (k.payment_amount !== undefined ? parsed(k.payment_amount) : parsed(k.gross_amount)), 0)
      const payment = paymentBase + paymentDelta

      let bankAccount = parent.bank_account
      for (let i = kors.length - 1; i >= 0; i--) {
        if (kors[i]!.bank_account) { bankAccount = kors[i]!.bank_account; break }
      }

      result.push({
        ...parent,
        net_amount: net.toFixed(2),
        vat_amount: vat.toFixed(2),
        gross_amount: gross.toFixed(2),
        payment_amount: payment.toFixed(2),
        bank_account: bankAccount,
        corrections: kors,
        has_corrections: true,
        paid_mismatch: kors.some(k => k.paid !== parent.paid),
        ignored_mismatch: kors.some(k => k.ignored !== parent.ignored),
        is_orphan_correction: false,
      })
    }

    for (const orphan of orphans) {
      result.push({
        ...orphan,
        corrections: [],
        has_corrections: false,
        paid_mismatch: false,
        ignored_mismatch: false,
        is_orphan_correction: true,
      })
    }

    return result
  })

  /**
   * Invoices in the currently selected direction. Everything user-facing funnels
   * through this — including the payment basket, which must never be offered an
   * invoice we issued ourselves.
   */
  const directionalInvoices = computed<EffectiveInvoice[]>(() =>
    effectiveInvoices.value.filter(i => i.role === direction.value),
  )

  const counts = computed(() => {
    let payable = 0
    let receivable = 0
    for (const i of effectiveInvoices.value) {
      if (i.role === 'seller') receivable++
      else payable++
    }
    return { payable, receivable }
  })

  function expandWithCorrections(ksefRefs: string[]): string[] {
    const expanded = new Set<string>()
    for (const ref of ksefRefs) {
      expanded.add(ref)
      const eff = effectiveInvoices.value.find(i => i.ksef_ref === ref)
      if (eff) {
        for (const c of eff.corrections) expanded.add(c.ksef_ref)
      }
    }
    return [...expanded]
  }

  async function listRaw(nip: string, includeIgnored: boolean): Promise<Invoice[]> {
    const base = `/api/invoices/${nip}`
    const res = await apiFetch(includeIgnored ? `${base}?include_ignored=true` : base)
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    return res.json()
  }

  /** Bumped by every fetch. Only the latest fetch may write the list. */
  let fetchSeq = 0

  async function fetchInvoices() {
    const auth = useAuthStore()
    const seq = ++fetchSeq
    const nip = auth.activeNip
    if (!nip) {
      invoices.value = []
      decryptedInvoices.value = []
      return
    }
    const aesKey = auth.aesKey
    if (!aesKey) {
      decryptError.value = 'Brak klucza szyfrującego — zaloguj się ponownie'
      decryptedInvoices.value = []
      return
    }
    loading.value = true
    try {
      const rows = await listRaw(nip, showIgnored.value)
      const { ok, failed } = await decryptRows(rows, nip, aesKey)
      // A switch of NIP during the fetch starts a newer fetch. If this older one
      // finished last, it would show one company's invoices under the other.
      if (seq !== fetchSeq) return
      invoices.value = rows
      decryptedInvoices.value = ok
      decryptError.value = failed > 0
        ? `Nie udało się odszyfrować ${failed} faktur(y)`
        : null
    } finally {
      if (seq === fetchSeq) loading.value = false
    }
  }

  async function updateFlags(ksefRef: string, flags: { ignored?: boolean; paid?: boolean }) {
    return bulkUpdateFlags([ksefRef], flags)
  }

  async function bulkUpdateFlags(ksefRefs: string[], flags: { ignored?: boolean; paid?: boolean }) {
    const snapshots = new Map<string, DecryptedInvoice>()
    for (const ref of ksefRefs) {
      const idx = decryptedInvoices.value.findIndex(i => i.ksef_ref === ref)
      if (idx >= 0) {
        const inv = decryptedInvoices.value[idx]!
        snapshots.set(ref, { ...inv })
        if (flags.ignored !== undefined) inv.ignored = flags.ignored
        if (flags.paid !== undefined) inv.paid = flags.paid
      }
    }

    try {
      const auth = useAuthStore()
      await Promise.all(ksefRefs.map(ref =>
        apiFetch(`/api/invoices/${auth.activeNip}/${encodeURIComponent(ref)}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(flags),
        }).then(res => {
          if (!res.ok) throw new Error(`HTTP ${res.status} for ${ref}`)
        })
      ))
      for (const ref of ksefRefs) {
        const rawIdx = invoices.value.findIndex(i => i.ksef_ref === ref)
        if (rawIdx >= 0) {
          const raw = invoices.value[rawIdx]!
          if (flags.ignored !== undefined) raw.ignored = flags.ignored
          if (flags.paid !== undefined) raw.paid = flags.paid
        }
      }
    } catch (e) {
      for (const [ref, snapshot] of snapshots) {
        const idx = decryptedInvoices.value.findIndex(i => i.ksef_ref === ref)
        if (idx >= 0) decryptedInvoices.value[idx] = snapshot
      }
      throw e
    }
  }

  const syncProgress = ref('')

  /**
   * Download new invoices for `nip` and store them under `nip`.
   *
   * The NIP, its token and the AES key are fixed when the sync starts. The sync
   * takes minutes (KSeF allows 16 downloads a minute), and the user can switch
   * NIP meanwhile. The sync must not follow that switch.
   */
  async function syncFromKsef(nip: string, accessToken: string, opts: SyncOptions = {}): Promise<number> {
    const auth = useAuthStore()
    const aesKey = auth.aesKey
    if (!aesKey) throw new Error('No AES key')

    // Fetch raw invoice list (without decrypting) to know which refs we already have.
    // Always include ignored — otherwise ignored invoices look "new" to KSeF and get redownloaded.
    const existingRefs = new Set((await listRaw(nip, true)).map(i => i.ksef_ref))

    const entities = useEntitiesStore()
    const { dateFrom, dateTo } = resolveSyncWindow(
      opts, entities.getNipLastSyncedAt(nip), new Date(),
    )

    syncProgress.value = `Pobieranie listy faktur z KSeF (NIP ${nip})...`
    const headers = await queryKsefInvoices(
      accessToken, dateFrom, dateTo, opts.subjectTypes ?? DEFAULT_SUBJECT_TYPES,
    )
    // Only after the query succeeds: a failed sweep must not advance the
    // watermark past months we never actually looked at. And only forwards —
    // syncing an explicit past range must not rewind it.
    entities.advanceNipLastSyncedAt(nip, dateTo.toISOString())

    const newHeaders = headers.filter(h => !existingRefs.has(h.ksefNumber))
    if (newHeaders.length === 0) {
      syncProgress.value = ''
      return 0
    }

    let synced = 0
    try {
      for (const header of newHeaders) {
        // KSeF rate limit: 16 requests/minute for invoice downloads
        if (synced > 0) await new Promise(r => setTimeout(r, 5000))
        synced++
        syncProgress.value = `Pobieranie faktury ${synced}/${newHeaders.length} (NIP ${nip})...`

        const xml = await downloadKsefInvoice(header.ksefNumber, accessToken)
        const data = parseInvoiceXml(xml, header.ksefNumber)
        data.xml = xml

        // Fill in amounts from metadata if XML parsing missed them
        if (data.gross_amount === '0.00' && header.grossAmount) {
          data.gross_amount = header.grossAmount.toFixed(2)
          data.net_amount = header.netAmount.toFixed(2)
          data.vat_amount = header.vatAmount.toFixed(2)
        }
        if (!data.seller_name && header.seller?.name) data.seller_name = header.seller.name
        if (!data.seller_nip && header.seller?.nip) data.seller_nip = header.seller.nip
        if (!data.currency) data.currency = header.currency

        await storeInvoice(nip, header.ksefNumber, data, aesKey)
      }
    } finally {
      syncProgress.value = ''
    }

    await fetchInvoices()
    return newHeaders.length
  }

  async function storeInvoice(nip: string, ksefRef: string, data: InvoiceData, aesKey: CryptoKey) {
    const plaintext = new TextEncoder().encode(JSON.stringify(data))
    const encrypted = await encryptBlob(aesKey, plaintext.buffer as ArrayBuffer)
    const res = await apiFetch(
      `/api/invoices/${nip}/${encodeURIComponent(ksefRef)}`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ encrypted_blob: arrayBufferToBase64(encrypted) }),
      },
    )
    if (!res.ok) throw new Error(`HTTP ${res.status} dla ${ksefRef}`)
  }

  async function redownloadInvoice(ksefRef: string): Promise<void> {
    await redownloadInvoices([ksefRef])
  }

  /** Re-download invoices into `nip`, which defaults to the NIP active at the call. */
  async function redownloadInvoices(ksefRefs: string[], nip?: string): Promise<void> {
    const auth = useAuthStore()
    const target = nip ?? auth.activeNip
    const aesKey = auth.aesKey
    if (!target || !aesKey) {
      throw new Error('Brak aktywnego NIP lub klucza szyfrującego')
    }

    const accessToken = await ksefTokenFor(target)
    for (const ksefRef of ksefRefs) {
      const xml = await downloadKsefInvoice(ksefRef, accessToken)
      const data = parseInvoiceXml(xml, ksefRef)
      data.xml = xml
      await storeInvoice(target, ksefRef, data, aesKey)
    }

    await fetchInvoices()
  }

  /** Parse line items on demand from stored XML. Mutates the decrypted invoice in place. */
  async function ensureLineItems(ksefRef: string) {
    const dec = decryptedInvoices.value.find(i => i.ksef_ref === ksefRef)
    if (!dec || dec.line_items) return

    const auth = useAuthStore()
    if (!auth.aesKey) return

    const inv = invoices.value.find(i => i.ksef_ref === ksefRef)
    if (!inv) return

    const encrypted = base64ToArrayBuffer(inv.encrypted_blob)
    const stored: InvoiceData = JSON.parse(new TextDecoder().decode(await decryptBlob(auth.aesKey, encrypted)))
    if (!stored.xml) return

    const parsed = parseInvoiceXml(stored.xml, ksefRef)
    dec.line_items = parsed.line_items
  }

  async function getInvoiceXml(ksefRef: string): Promise<string | null> {
    const auth = useAuthStore()
    if (!auth.aesKey) return null
    const inv = invoices.value.find(i => i.ksef_ref === ksefRef)
    if (!inv) return null
    const encrypted = base64ToArrayBuffer(inv.encrypted_blob)
    const stored: InvoiceData = JSON.parse(new TextDecoder().decode(await decryptBlob(auth.aesKey, encrypted)))
    return stored.xml ?? null
  }

  return {
    invoices, decryptedInvoices, effectiveInvoices, directionalInvoices, counts, decryptError,
    showIgnored, showPaid, loading, syncProgress, direction,
    fetchInvoices, updateFlags, bulkUpdateFlags, expandWithCorrections,
    syncFromKsef, redownloadInvoice, redownloadInvoices, ensureLineItems, getInvoiceXml,
  }
})
