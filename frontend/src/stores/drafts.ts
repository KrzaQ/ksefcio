import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { apiFetch } from '../api'
import { useAuthStore } from './auth'
import { decryptBlob, base64ToArrayBuffer } from '../crypto'
import { parseInvoiceXml } from '../invoiceParser'
import type { InvoiceData } from './invoices'

export interface Draft {
  draft_id: string
  encrypted_blob: string // base64
  created_at: string
  updated_at: string
}

/** What the agent stores in the blob. The XML is the document; the note is the
 *  agent's own commentary about it, and is deliberately kept distinguishable. */
export interface DraftPayload {
  xml: string
  note?: string
}

export interface DecryptedDraft {
  draft_id: string
  created_at: string
  note?: string
  xml: string
  /** Parsed from `xml` on the fly. Never stored, never trusted from the agent —
   *  what you see in the review screen is what the XML actually says. */
  parsed: InvoiceData
  parseError?: string
}

export const useDraftsStore = defineStore('drafts', () => {
  const drafts = ref<DecryptedDraft[]>([])
  const loading = ref(false)
  const error = ref<string | null>(null)

  const count = computed(() => drafts.value.length)

  /** Bumped by every fetch. Only the latest fetch may write the list. */
  let fetchSeq = 0

  async function fetchDrafts() {
    const auth = useAuthStore()
    const seq = ++fetchSeq
    const nip = auth.activeNip
    const aesKey = auth.aesKey
    if (!nip || !aesKey) {
      drafts.value = []
      return
    }
    loading.value = true
    error.value = null
    try {
      const res = await apiFetch(`/api/drafts/${nip}`)
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const rows: Draft[] = await res.json()

      const results = await Promise.allSettled(
        rows.map(async (row): Promise<DecryptedDraft> => {
          const plaintext = await decryptBlob(aesKey, base64ToArrayBuffer(row.encrypted_blob))
          const payload: DraftPayload = JSON.parse(new TextDecoder().decode(plaintext))

          // A draft that cannot be parsed must still be listed — otherwise a
          // malformed one becomes invisible and undeletable from the UI.
          let parsed: InvoiceData
          let parseError: string | undefined
          try {
            parsed = parseInvoiceXml(payload.xml, row.draft_id)
          } catch (e) {
            parsed = {} as InvoiceData
            parseError = e instanceof Error ? e.message : 'Nie udało się sparsować XML'
          }

          return {
            draft_id: row.draft_id,
            created_at: row.created_at,
            note: payload.note,
            xml: payload.xml,
            parsed,
            parseError,
          }
        }),
      )

      const ok: DecryptedDraft[] = []
      let failed = 0
      for (const r of results) {
        if (r.status === 'fulfilled') ok.push(r.value)
        else failed++
      }
      // A newer fetch exists after a switch of NIP. Showing this older result
      // would offer one company's drafts for sending under the other.
      if (seq !== fetchSeq) return
      drafts.value = ok
      if (failed > 0) error.value = `Nie udało się odszyfrować ${failed} szkic(ów)`
    } catch (e) {
      if (seq === fetchSeq) error.value = e instanceof Error ? e.message : 'Nieznany błąd'
      throw e
    } finally {
      if (seq === fetchSeq) loading.value = false
    }
  }

  /** Delete a draft of `nip`, which defaults to the NIP active at the call. */
  async function deleteDraft(draftId: string, nip?: string) {
    const auth = useAuthStore()
    const target = nip ?? auth.activeNip
    if (!target) throw new Error('Brak aktywnego NIP')
    const res = await apiFetch(
      `/api/drafts/${target}/${encodeURIComponent(draftId)}`,
      { method: 'DELETE' },
    )
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    drafts.value = drafts.value.filter(d => d.draft_id !== draftId)
  }

  return { drafts, count, loading, error, fetchDrafts, deleteDraft }
})
