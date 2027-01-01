<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { useDraftsStore, type DecryptedDraft } from '../stores/drafts'
import { useAuthStore } from '../stores/auth'
import { useInvoicesStore } from '../stores/invoices'
import { ksefTokenFor } from '../ksef'
import { sendInvoiceToKsef, KsefSendError, type SendResult } from '../ksefSend'
import { checkDraft, blockingFindings, type Finding } from '../draftChecks'

const store = useDraftsStore()
const auth = useAuthStore()
const invoices = useInvoicesStore()

const expanded = ref<string | null>(null)
const showXml = ref<string | null>(null)
const busy = ref<string | null>(null)
const actionError = ref('')
const actionErrorDetails = ref<string[]>([])
const confirmingAccept = ref<string | null>(null)
const sendProgress = ref('')
const sent = ref<SendResult | null>(null)
/** Set when the invoice was issued but could not be fetched back locally. */
const sentButNotDownloaded = ref(false)
/** Draft ids whose blocking findings the user has explicitly accepted. */
const acknowledged = ref<Set<string>>(new Set())

/**
 * KSeF checks structure and nothing else, and an issued invoice cannot be
 * withdrawn — so this screen is the last place a wrong invoice can be stopped.
 * Findings are computed from the stored XML rather than from anything the agent
 * claimed about it.
 */
const findingsFor = computed(() => {
  const issuedNumbers: string[] = []
  const knownBuyerNips: string[] = []
  for (const inv of invoices.decryptedInvoices) {
    if (inv.role === 'seller') {
      if (inv.invoice_number) issuedNumbers.push(inv.invoice_number)
      if (inv.buyer_nip) knownBuyerNips.push(inv.buyer_nip)
    }
  }
  const byDraft = new Map<string, Finding[]>()
  for (const draft of store.drafts) {
    // A draft whose XML would not parse has nothing to check; the parse error is
    // already shown, and guessing at half-read fields would only add noise.
    byDraft.set(draft.draft_id, draft.parseError
      ? []
      : checkDraft(draft.xml, draft.parsed, { issuedNumbers, knownBuyerNips }))
  }
  return byDraft
})

function findings(draftId: string): Finding[] {
  return findingsFor.value.get(draftId) ?? []
}

function blockers(draftId: string): Finding[] {
  return blockingFindings(findings(draftId))
}

function needsAcknowledgement(draftId: string): boolean {
  return blockers(draftId).length > 0 && !acknowledged.value.has(draftId)
}

function toggleAcknowledged(draftId: string) {
  const next = new Set(acknowledged.value)
  if (next.has(draftId)) next.delete(draftId)
  else next.add(draftId)
  acknowledged.value = next
}

const SEVERITY_CLASS: Record<string, string> = {
  error: 'border-red-700/60 bg-red-950/30 text-red-300',
  warning: 'border-amber-700/60 bg-amber-950/30 text-amber-300',
  info: 'border-gray-700 bg-gray-800/40 text-gray-300',
}
const SEVERITY_ICON: Record<string, string> = { error: '!', warning: '!', info: 'i' }

onMounted(() => store.fetchDrafts())
watch(() => auth.activeNip, () => store.fetchDrafts())

function toggle(draft: DecryptedDraft) {
  expanded.value = expanded.value === draft.draft_id ? null : draft.draft_id
  confirmingAccept.value = null
}

function clearError() {
  actionError.value = ''
  actionErrorDetails.value = []
}

async function reject(draft: DecryptedDraft) {
  busy.value = draft.draft_id
  clearError()
  try {
    await store.deleteDraft(draft.draft_id)
    expanded.value = null
  } catch (e) {
    actionError.value = e instanceof Error ? e.message : 'Nieznany błąd'
  } finally {
    busy.value = null
  }
}

/**
 * Send to KSeF, then discard the draft.
 *
 * The draft is deleted only after KSeF has accepted the invoice. Deleting first
 * would lose the document if the send failed; leaving it after success is the
 * safer failure — a leftover draft is visible and removable, and the duplicate
 * check catches it before it could be sent twice.
 */
async function accept(draft: DecryptedDraft) {
  // Fixed here: the send and the download that follows take a while, and the
  // user can switch NIP meanwhile.
  const nip = auth.activeNip
  if (!nip) {
    actionError.value = 'Brak aktywnego NIP'
    return
  }
  busy.value = draft.draft_id
  clearError()
  sent.value = null
  sentButNotDownloaded.value = false
  try {
    if (!auth.ksefTokens[nip]) sendProgress.value = 'Uwierzytelnianie w KSeF...'
    const accessToken = await ksefTokenFor(nip)

    const result = await sendInvoiceToKsef(
      accessToken, draft.xml, msg => { sendProgress.value = msg },
    )

    sendProgress.value = 'Usuwanie szkicu...'
    await store.deleteDraft(draft.draft_id, nip)

    sent.value = result
    expanded.value = null
    confirmingAccept.value = null

    // Fetch the one invoice we just issued so it shows up under Należności
    // immediately. It has to be downloaded by KSeF number — fetchInvoices() only
    // re-reads what is already stored locally, so on its own it would show
    // nothing until the next manual sync. A targeted download costs one request
    // and, unlike a sync, none of the 20/hour metadata query budget.
    sendProgress.value = 'Pobieranie wystawionej faktury...'
    try {
      await invoices.redownloadInvoices([result.ksefNumber], nip)
    } catch {
      // Non-fatal — the invoice is issued either way — but not silent. Anything
      // reconciling against the local store would otherwise see no invoice and
      // conclude the draft was rejected, and could hand out its number again.
      sentButNotDownloaded.value = true
      invoices.fetchInvoices().catch(() => {})
    }
  } catch (e) {
    if (e instanceof KsefSendError) {
      actionError.value = e.message
      actionErrorDetails.value = e.details
    } else {
      actionError.value = e instanceof Error ? e.message : 'Nieznany błąd'
    }
  } finally {
    busy.value = null
    sendProgress.value = ''
  }
}
</script>

<template>
  <div>
    <div v-if="store.error" class="bg-red-950/40 text-red-400 text-sm px-3 py-2 rounded mb-4">
      {{ store.error }}
    </div>
    <div v-if="actionError" class="bg-red-950/40 text-red-400 text-sm px-3 py-2 rounded mb-4">
      {{ actionError }}
      <ul v-if="actionErrorDetails.length" class="mt-2 list-disc list-inside text-red-300/90 text-xs space-y-1">
        <li v-for="(d, i) in actionErrorDetails" :key="i">{{ d }}</li>
      </ul>
    </div>

    <div v-if="sendProgress" class="bg-amber-950/40 text-amber-400 text-sm px-3 py-2 rounded mb-4">
      {{ sendProgress }}
    </div>

    <div v-if="sent" class="bg-green-950/40 border border-green-800/60 text-green-300 text-sm px-3 py-3 rounded mb-4">
      <div class="font-medium mb-1">Faktura wystawiona w KSeF</div>
      <dl class="text-xs space-y-0.5 text-green-300/90">
        <div><dt class="inline text-green-400/70">Numer KSeF:</dt> <dd class="inline font-mono">{{ sent.ksefNumber }}</dd></div>
        <div v-if="sent.invoiceNumber"><dt class="inline text-green-400/70">Numer faktury:</dt> <dd class="inline">{{ sent.invoiceNumber }}</dd></div>
        <div v-if="sent.acquisitionDate"><dt class="inline text-green-400/70">Przyjęto:</dt> <dd class="inline">{{ sent.acquisitionDate }}</dd></div>
      </dl>
      <p v-if="sentButNotDownloaded" class="mt-2 text-xs text-amber-300 border-l-2 border-amber-600 pl-2">
        Nie udało się pobrać wystawionej faktury do ksefcio — zsynchronizuj, żeby
        pojawiła się w Należnościach.
      </p>
      <a v-if="sent.upoDownloadUrl" :href="sent.upoDownloadUrl" target="_blank" rel="noopener"
        class="inline-block mt-2 text-xs underline hover:text-green-200">Pobierz UPO</a>
      <button @click="sent = null" class="ml-3 text-xs text-green-400/60 hover:text-green-300 underline">ukryj</button>
    </div>

    <div v-if="store.loading" class="text-gray-500 text-sm">Ładowanie…</div>

    <div v-else-if="store.drafts.length === 0" class="text-gray-500 text-sm">
      Brak szkiców do sprawdzenia.
    </div>

    <div v-else class="space-y-2">
      <div
        v-for="draft in store.drafts"
        :key="draft.draft_id"
        class="border border-gray-700 rounded"
      >
        <button
          @click="toggle(draft)"
          class="w-full flex items-center gap-3 px-4 py-3 text-left hover:bg-gray-800/50"
        >
          <span class="text-gray-500 text-xs">{{ expanded === draft.draft_id ? '▾' : '▸' }}</span>
          <span class="font-medium text-gray-200">
            {{ draft.parsed.invoice_number || '(brak numeru)' }}
          </span>
          <span class="text-gray-400 text-sm">{{ draft.parsed.buyer_name || '—' }}</span>
          <span class="ml-auto font-mono text-sm text-gray-300">
            {{ draft.parsed.gross_amount || '—' }} {{ draft.parsed.currency || '' }}
          </span>
          <span v-if="draft.parseError" class="text-red-400 text-xs">błąd parsowania</span>
          <span v-else-if="blockers(draft.draft_id).length"
            class="text-xs px-1.5 py-0.5 rounded bg-red-950/60 text-red-300 border border-red-800/60">
            {{ blockers(draft.draft_id).length }} do sprawdzenia
          </span>
        </button>

        <div v-if="expanded === draft.draft_id" class="border-t border-gray-700 px-4 py-3">
          <div v-if="draft.parseError" class="bg-red-950/40 text-red-400 text-sm px-3 py-2 rounded mb-3">
            Nie udało się sparsować XML: {{ draft.parseError }}. Sprawdź surowy XML poniżej.
          </div>

          <ul v-if="findings(draft.draft_id).length" class="space-y-1.5 mb-3">
            <li v-for="f in findings(draft.draft_id)" :key="f.code"
              :class="['border rounded px-3 py-2 text-sm flex gap-2', SEVERITY_CLASS[f.severity]]">
              <span class="font-mono text-xs opacity-70 mt-0.5">{{ SEVERITY_ICON[f.severity] }}</span>
              <span>
                {{ f.message }}
                <span v-if="f.detail" class="block text-xs opacity-70 mt-0.5">{{ f.detail }}</span>
              </span>
            </li>
          </ul>

          <div v-if="draft.note" class="mb-3 text-sm text-gray-400 border-l-2 border-gray-700 pl-3">
            <span class="text-gray-500">Notatka agenta:</span> {{ draft.note }}
          </div>

          <dl class="grid grid-cols-2 gap-x-6 gap-y-1.5 text-sm mb-3">
            <div><dt class="text-gray-500 inline">Numer:</dt> <dd class="inline text-gray-200">{{ draft.parsed.invoice_number || '—' }}</dd></div>
            <div><dt class="text-gray-500 inline">Data wystawienia:</dt> <dd class="inline text-gray-200">{{ draft.parsed.issue_date || '—' }}</dd></div>
            <div>
              <dt class="text-gray-500 inline">Sprzedawca:</dt>
              <dd class="inline text-gray-200">{{ draft.parsed.seller_name || '—' }} ({{ draft.parsed.seller_nip || '—' }})</dd>
              <dd v-if="draft.parsed.seller_address_line1" class="text-gray-400 text-xs">
                {{ draft.parsed.seller_address_line1 }}<span v-if="draft.parsed.seller_address_line2">, {{ draft.parsed.seller_address_line2 }}</span>
              </dd>
            </div>
            <div>
              <dt class="text-gray-500 inline">Nabywca:</dt>
              <dd class="inline text-gray-200">{{ draft.parsed.buyer_name || '—' }} ({{ draft.parsed.buyer_nip || '—' }})</dd>
              <!-- The address is on the document and nothing downstream checks it,
                   so it has to be readable here or a wrong one goes out unseen. -->
              <dd v-if="draft.parsed.buyer_address_line1" class="text-gray-400 text-xs">
                {{ draft.parsed.buyer_address_line1 }}<span v-if="draft.parsed.buyer_address_line2">, {{ draft.parsed.buyer_address_line2 }}</span>
              </dd>
              <dd v-else class="text-amber-400/80 text-xs">brak adresu w dokumencie</dd>
            </div>
            <div><dt class="text-gray-500 inline">Netto:</dt> <dd class="inline font-mono text-gray-200">{{ draft.parsed.net_amount || '—' }}</dd></div>
            <div><dt class="text-gray-500 inline">VAT:</dt> <dd class="inline font-mono text-gray-200">{{ draft.parsed.vat_amount || '—' }}</dd></div>
            <template v-if="draft.parsed.currency && draft.parsed.currency !== 'PLN'">
              <div><dt class="text-gray-500 inline">Kurs:</dt> <dd class="inline font-mono text-gray-200">{{ draft.parsed.exchange_rate || '—' }} PLN/{{ draft.parsed.currency }}</dd></div>
              <div><dt class="text-gray-500 inline">VAT w PLN:</dt> <dd class="inline font-mono text-gray-200">{{ draft.parsed.vat_amount_pln || '—' }}</dd></div>
            </template>
            <div><dt class="text-gray-500 inline">Brutto:</dt> <dd class="inline font-mono text-gray-200">{{ draft.parsed.gross_amount || '—' }} {{ draft.parsed.currency || '' }}</dd></div>
            <div><dt class="text-gray-500 inline">Termin płatności:</dt> <dd class="inline text-gray-200">{{ draft.parsed.due_date || '—' }}</dd></div>
            <div class="col-span-2"><dt class="text-gray-500 inline">Konto:</dt> <dd class="inline font-mono text-xs text-gray-200">{{ draft.parsed.bank_account || '—' }}</dd></div>
          </dl>

          <table v-if="draft.parsed.line_items?.length" class="w-full text-sm mb-3">
            <thead>
              <tr class="text-gray-500 text-xs border-b border-gray-700">
                <th class="text-left py-1">Pozycja</th>
                <th class="text-right py-1">Ilość</th>
                <th class="text-right py-1">Cena</th>
                <th class="text-right py-1">Netto</th>
                <th class="text-right py-1">VAT</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(item, i) in draft.parsed.line_items" :key="i" class="border-b border-gray-800">
                <td class="py-1 text-gray-300">{{ item.description }}</td>
                <td class="py-1 text-right font-mono text-gray-400">{{ item.quantity || '—' }}</td>
                <td class="py-1 text-right font-mono text-gray-400">{{ item.unit_price || '—' }}</td>
                <td class="py-1 text-right font-mono text-gray-300">{{ item.net_amount }}</td>
                <td class="py-1 text-right font-mono text-gray-400">{{ item.vat_rate || '—' }}</td>
              </tr>
            </tbody>
          </table>

          <button
            @click="showXml = showXml === draft.draft_id ? null : draft.draft_id"
            class="text-xs text-gray-500 hover:text-gray-300 underline mb-3"
          >
            {{ showXml === draft.draft_id ? 'Ukryj' : 'Pokaż' }} surowy XML
          </button>
          <pre
            v-if="showXml === draft.draft_id"
            class="bg-gray-950 border border-gray-800 rounded p-3 text-xs text-gray-400 overflow-x-auto mb-3"
          >{{ draft.xml }}</pre>

          <div class="flex items-center gap-3">
            <template v-if="confirmingAccept === draft.draft_id">
              <span class="text-sm text-amber-400">
                Wystawić w KSeF? Faktury nie da się później usunąć — tylko skorygować.
              </span>
              <button @click="accept(draft)" :disabled="busy === draft.draft_id"
                class="border border-amber-600 text-amber-400 px-3 py-1.5 rounded text-sm hover:bg-amber-950/40 disabled:opacity-50">
                {{ busy === draft.draft_id ? 'Wysyłanie...' : 'Tak, wystaw' }}
              </button>
              <button @click="confirmingAccept = null"
                class="text-gray-500 hover:text-gray-300 text-sm underline">
                Anuluj
              </button>
            </template>
            <template v-else>
              <label v-if="blockers(draft.draft_id).length"
                class="flex items-center gap-1.5 text-xs text-red-300 cursor-pointer">
                <input type="checkbox" :checked="acknowledged.has(draft.draft_id)"
                  @change="toggleAcknowledged(draft.draft_id)" />
                Rozumiem zastrzeżenia i chcę wystawić
              </label>
              <button @click="confirmingAccept = draft.draft_id"
                :disabled="busy === draft.draft_id || needsAcknowledgement(draft.draft_id)"
                :title="needsAcknowledgement(draft.draft_id)
                  ? 'Potwierdź zastrzeżenia powyżej' : ''"
                class="border border-amber-600 text-amber-400 px-3 py-1.5 rounded text-sm hover:bg-amber-950/40 disabled:opacity-50 disabled:cursor-not-allowed">
                Akceptuj
              </button>
              <button @click="reject(draft)" :disabled="busy === draft.draft_id"
                class="border border-gray-600 text-gray-300 px-3 py-1.5 rounded text-sm hover:bg-gray-800 disabled:opacity-50">
                Odrzuć
              </button>
            </template>
            <span class="ml-auto text-xs text-gray-600 font-mono">{{ draft.draft_id }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
