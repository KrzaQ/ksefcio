<script setup lang="ts">
import { ref, onMounted, watch } from 'vue'
import { useDraftsStore, type DecryptedDraft } from '../stores/drafts'
import { useAuthStore } from '../stores/auth'

const store = useDraftsStore()
const auth = useAuthStore()

const expanded = ref<string | null>(null)
const showXml = ref<string | null>(null)
const busy = ref<string | null>(null)
const actionError = ref('')
const confirmingAccept = ref<string | null>(null)

onMounted(() => store.fetchDrafts())
watch(() => auth.activeNip, () => store.fetchDrafts())

function toggle(draft: DecryptedDraft) {
  expanded.value = expanded.value === draft.draft_id ? null : draft.draft_id
  confirmingAccept.value = null
}

async function reject(draft: DecryptedDraft) {
  busy.value = draft.draft_id
  actionError.value = ''
  try {
    await store.deleteDraft(draft.draft_id)
    expanded.value = null
  } catch (e) {
    actionError.value = e instanceof Error ? e.message : 'Nieznany błąd'
  } finally {
    busy.value = null
  }
}

// Sending to KSeF is step 5. Until then acceptance only discards the draft, and
// the button says so — an "accept" that silently did nothing would be worse than
// no button at all.
async function accept(draft: DecryptedDraft) {
  busy.value = draft.draft_id
  actionError.value = ''
  try {
    await store.deleteDraft(draft.draft_id)
    expanded.value = null
    confirmingAccept.value = null
  } catch (e) {
    actionError.value = e instanceof Error ? e.message : 'Nieznany błąd'
  } finally {
    busy.value = null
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
    </div>

    <div class="bg-amber-950/30 border border-amber-800/60 text-amber-300/90 text-sm px-3 py-2 rounded mb-4">
      Wysyłka do KSeF nie jest jeszcze podłączona. „Akceptuj” usuwa szkic bez wystawiania faktury.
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
        </button>

        <div v-if="expanded === draft.draft_id" class="border-t border-gray-700 px-4 py-3">
          <div v-if="draft.parseError" class="bg-red-950/40 text-red-400 text-sm px-3 py-2 rounded mb-3">
            Nie udało się sparsować XML: {{ draft.parseError }}. Sprawdź surowy XML poniżej.
          </div>

          <div v-if="draft.note" class="mb-3 text-sm text-gray-400 border-l-2 border-gray-700 pl-3">
            <span class="text-gray-500">Notatka agenta:</span> {{ draft.note }}
          </div>

          <dl class="grid grid-cols-2 gap-x-6 gap-y-1.5 text-sm mb-3">
            <div><dt class="text-gray-500 inline">Numer:</dt> <dd class="inline text-gray-200">{{ draft.parsed.invoice_number || '—' }}</dd></div>
            <div><dt class="text-gray-500 inline">Data wystawienia:</dt> <dd class="inline text-gray-200">{{ draft.parsed.issue_date || '—' }}</dd></div>
            <div><dt class="text-gray-500 inline">Sprzedawca:</dt> <dd class="inline text-gray-200">{{ draft.parsed.seller_name || '—' }} ({{ draft.parsed.seller_nip || '—' }})</dd></div>
            <div><dt class="text-gray-500 inline">Nabywca:</dt> <dd class="inline text-gray-200">{{ draft.parsed.buyer_name || '—' }} ({{ draft.parsed.buyer_nip || '—' }})</dd></div>
            <div><dt class="text-gray-500 inline">Netto:</dt> <dd class="inline font-mono text-gray-200">{{ draft.parsed.net_amount || '—' }}</dd></div>
            <div><dt class="text-gray-500 inline">VAT:</dt> <dd class="inline font-mono text-gray-200">{{ draft.parsed.vat_amount || '—' }}</dd></div>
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
              <span class="text-sm text-amber-400">Na pewno? Szkic zostanie usunięty.</span>
              <button @click="accept(draft)" :disabled="busy === draft.draft_id"
                class="border border-amber-600 text-amber-400 px-3 py-1.5 rounded text-sm hover:bg-amber-950/40 disabled:opacity-50">
                Tak, akceptuj
              </button>
              <button @click="confirmingAccept = null"
                class="text-gray-500 hover:text-gray-300 text-sm underline">
                Anuluj
              </button>
            </template>
            <template v-else>
              <button @click="confirmingAccept = draft.draft_id" :disabled="busy === draft.draft_id"
                class="border border-amber-600 text-amber-400 px-3 py-1.5 rounded text-sm hover:bg-amber-950/40 disabled:opacity-50">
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
