<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { useInvoicesStore, type DecryptedInvoice, type EffectiveInvoice } from '../stores/invoices'
import { useAuthStore } from '../stores/auth'
import { useEntitiesStore } from '../stores/entities'
import { useDraftsStore } from '../stores/drafts'
import { authenticateKsef } from '../ksef'
import { generateTransferFiles, downloadFile, cleanAccount } from '../transferGenerator'
import DraftsPanel from '../components/DraftsPanel.vue'
import {
  periodRange, rollingRange, estimateRequests, toDateInput,
  type Granularity, type SyncRange,
} from '../syncRange'
import { DEFAULT_SUBJECT_TYPES } from '../ksef'

const store = useInvoicesStore()
const auth = useAuthStore()
const entities = useEntitiesStore()
const drafts = useDraftsStore()

/** Drafts share the tab bar with the two invoice directions but are a different
 *  kind of thing, so they get their own state rather than a third direction. */
const tab = ref<'invoices' | 'drafts'>('invoices')

type SortKey = 'issue_date' | 'seller_name' | 'gross_amount'
const sortKey = ref<SortKey>('issue_date')
const sortAsc = ref(false)

// KSeF sync state
const syncing = ref(false)
const syncError = ref('')
const nipInput = ref('')

onMounted(() => {
  // Pre-fill NIP input from activeNip or identity
  if (auth.activeNip) {
    nipInput.value = auth.activeNip
  } else if (auth.identity && auth.identity.length === 10) {
    nipInput.value = auth.identity
  }
  store.fetchInvoices()
  drafts.fetchDrafts()
})

watch(() => auth.activeNip, () => {
  selectedRefs.value = new Set()
  store.fetchInvoices()
})
watch(() => store.showIgnored, () => store.fetchInvoices())
// Selection is per-direction: a ref selected under Zobowiązania must not survive
// a switch to Należności, where it would be invisible but still counted.
watch(() => store.direction, () => {
  selectedRefs.value = new Set()
})

function selectNip(nip: string) {
  auth.activeNip = nip
  nipInput.value = nip
}

const filteredInvoices = computed<EffectiveInvoice[]>(() => {
  // directionalInvoices, not effectiveInvoices: selection and the payment basket
  // both derive from this list, and an invoice we issued must never end up in a
  // transfer file.
  let list = store.directionalInvoices
  if (!store.showPaid) {
    list = list.filter(i => !i.paid)
  }

  const key = sortKey.value
  const dir = sortAsc.value ? 1 : -1
  return [...list].sort((a, b) => {
    if (key === 'gross_amount') {
      return dir * (parseFloat(a.gross_amount) - parseFloat(b.gross_amount))
    }
    return dir * String(a[key]).localeCompare(String(b[key]), 'pl')
  })
})

function toggleSort(key: SortKey) {
  if (sortKey.value === key) {
    sortAsc.value = !sortAsc.value
  } else {
    sortKey.value = key
    sortAsc.value = key !== 'issue_date'
  }
}

function sortIndicator(key: SortKey): string {
  if (sortKey.value !== key) return ''
  return sortAsc.value ? ' \u25B2' : ' \u25BC'
}

const amountFmt = new Intl.NumberFormat('pl-PL', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

function formatAmount(value: string): string {
  const n = parseFloat(value)
  return isNaN(n) ? value : amountFmt.format(n)
}

function formatDelta(value?: string): string {
  if (value === undefined || value === '') return ''
  const n = parseFloat(value)
  if (isNaN(n)) return value
  const formatted = amountFmt.format(Math.abs(n))
  if (n > 0) return `+${formatted}`
  if (n < 0) return `\u2212${formatted}`
  return formatted
}

function lineItemGross(net: string, vatRate?: string): string {
  const netNum = parseFloat(net)
  if (isNaN(netNum)) return ''
  const rateNum = vatRate ? parseFloat(vatRate) : NaN
  const gross = isNaN(rateNum) ? netNum : netNum * (1 + rateNum / 100)
  return amountFmt.format(gross)
}

async function togglePaid(inv: EffectiveInvoice) {
  const target = !inv.paid || inv.paid_mismatch
  await store.bulkUpdateFlags(store.expandWithCorrections([inv.ksef_ref]), { paid: target })
}

async function toggleIgnored(inv: EffectiveInvoice) {
  const target = !inv.ignored || inv.ignored_mismatch
  await store.bulkUpdateFlags(store.expandWithCorrections([inv.ksef_ref]), { ignored: target })
}

async function toggleCorrectionPaid(c: DecryptedInvoice) {
  await store.bulkUpdateFlags([c.ksef_ref], { paid: !c.paid })
}

async function toggleCorrectionIgnored(c: DecryptedInvoice) {
  await store.bulkUpdateFlags([c.ksef_ref], { ignored: !c.ignored })
}

// Inline detail expansion
const expandedRef = ref<string | null>(null)

function toggleExpand(inv: EffectiveInvoice) {
  if (expandedRef.value === inv.ksef_ref) {
    expandedRef.value = null
  } else {
    expandedRef.value = inv.ksef_ref
    store.ensureLineItems(inv.ksef_ref)
  }
}

// Redownload
const redownloading = ref(false)
const redownloadError = ref('')

async function redownload(ksefRef: string) {
  redownloading.value = true
  redownloadError.value = ''
  try {
    await store.redownloadInvoices(store.expandWithCorrections([ksefRef]))
  } catch (e) {
    redownloadError.value = e instanceof Error ? e.message : 'Nieznany błąd'
  } finally {
    redownloading.value = false
  }
}

async function copyXml(ksefRef: string) {
  const xml = await store.getInvoiceXml(ksefRef)
  if (xml) {
    await navigator.clipboard.writeText(xml)
  }
}

// Multi-select
const selectedRefs = ref<Set<string>>(new Set())

const allVisibleSelected = computed(() =>
  filteredInvoices.value.length > 0 &&
  filteredInvoices.value.every(inv => selectedRefs.value.has(inv.ksef_ref))
)

const selectedInvoices = computed(() =>
  filteredInvoices.value.filter(inv => selectedRefs.value.has(inv.ksef_ref))
)

const anySelectedMissingAccount = computed(() =>
  selectedInvoices.value.some(inv => !inv.bank_account)
)

function toggleSelect(inv: EffectiveInvoice) {
  const s = new Set(selectedRefs.value)
  if (s.has(inv.ksef_ref)) s.delete(inv.ksef_ref)
  else s.add(inv.ksef_ref)
  selectedRefs.value = s
}

function toggleSelectAll() {
  if (allVisibleSelected.value) {
    selectedRefs.value = new Set()
  } else {
    selectedRefs.value = new Set(filteredInvoices.value.map(inv => inv.ksef_ref))
  }
}

function selectUnpaid() {
  selectedRefs.value = new Set(
    filteredInvoices.value.filter(inv => !inv.paid && !inv.ignored).map(inv => inv.ksef_ref)
  )
}

// Bulk actions
const bulkActionError = ref('')
const bulkActionLoading = ref(false)

async function bulkAction(flags: { ignored?: boolean; paid?: boolean }) {
  bulkActionLoading.value = true
  bulkActionError.value = ''
  try {
    await store.bulkUpdateFlags(store.expandWithCorrections([...selectedRefs.value]), flags)
  } catch (e) {
    bulkActionError.value = e instanceof Error ? e.message : 'Nieznany błąd'
  } finally {
    bulkActionLoading.value = false
  }
}

// Transfer generation
const showBankAccountPrompt = ref(false)
const bankAccountInput = ref('')

function handleGenerate() {
  const nip = auth.activeNip
  if (!nip) return
  const savedAccount = entities.getNipBankAccount(nip)
  if (!savedAccount) {
    showBankAccountPrompt.value = true
    return
  }
  doGenerate(savedAccount)
}

function saveBankAccountAndGenerate() {
  const nip = auth.activeNip
  if (!nip) return
  const account = cleanAccount(bankAccountInput.value)
  if (account.length !== 26) {
    bulkActionError.value = 'Numer konta musi mieć 26 cyfr'
    return
  }
  entities.setNipBankAccount(nip, account)
  showBankAccountPrompt.value = false
  doGenerate(account)
}

function doGenerate(senderAccount: string) {
  const entity = entities.getActive()
  if (!entity) return

  const config = {
    senderAccount,
    senderName: entity.name,
    titleTemplate: entities.transferTitleTemplate,
  }

  const invs = selectedInvoices.value.filter(inv => inv.bank_account)
  const files = generateTransferFiles(invs, config)
  const dateStr = new Date().toISOString().slice(0, 10)

  files.forEach((content, idx) => {
    const suffix = files.length > 1 ? `_${idx + 1}` : ''
    downloadFile(content, `przelewy_${dateStr}${suffix}.csv`)
  })
}

async function startSync() {
  syncError.value = ''
  const nip = nipInput.value.replace(/\s/g, '')
  if (!/^\d{10}$/.test(nip)) {
    syncError.value = 'NIP musi mieć 10 cyfr'
    return
  }
  await doSync(nip)
}

// Empty = resume from the last sync (the store's default).
const syncFrom = ref('')
const syncTo = ref('')
const showSyncRange = ref(false)

// Range picker. A granularity plus an offset expresses every calendar-aligned
// range without a list of presets; rolling windows need their own control
// because they do not start on a boundary.
const granularity = ref<Granularity>('month')
const periodOffset = ref(0)

const GRANULARITIES: { value: Granularity; label: string }[] = [
  { value: 'month', label: 'Miesiąc' },
  { value: 'quarter', label: 'Kwartał' },
  { value: 'year', label: 'Rok' },
]

const currentPeriod = computed<SyncRange>(
  () => periodRange(granularity.value, periodOffset.value, new Date()))

/** The range that would actually be synced, or null to resume from last sync. */
const chosenRange = computed<SyncRange | null>(() => {
  if (!syncFrom.value && !syncTo.value) return null
  const from = syncFrom.value ? new Date(`${syncFrom.value}T00:00:00`) : new Date(0)
  const to = syncTo.value ? new Date(`${syncTo.value}T23:59:59`) : new Date()
  return { from, to, label: '' }
})

/** KSeF allows 20 metadata requests an hour; a year of both directions is 8. */
const estimatedRequests = computed(() => {
  const range = chosenRange.value
  if (!range) return null
  return estimateRequests(range, DEFAULT_SUBJECT_TYPES.length)
})

function applyRange(range: SyncRange) {
  syncFrom.value = toDateInput(range.from)
  syncTo.value = toDateInput(range.to)
}

function stepPeriod(direction: number) {
  periodOffset.value += direction
  applyRange(currentPeriod.value)
}

function selectGranularity(value: Granularity) {
  granularity.value = value
  periodOffset.value = 0
  applyRange(currentPeriod.value)
}

function applyRolling(months: number) {
  applyRange(rollingRange(months, new Date()))
}

function clearRange() {
  syncFrom.value = ''
  syncTo.value = ''
  periodOffset.value = 0
}

async function doSync(nip: string) {
  syncing.value = true
  syncError.value = ''
  try {
    const tokens = await authenticateKsef(nip)
    auth.ksefAccessToken = tokens.accessToken
    auth.activeNip = nip
    if (!auth.knownNips.includes(nip)) {
      auth.knownNips.push(nip)
    }
    // Persist verified NIP to entity in localStorage
    const entity = entities.getActive()
    if (entity && !entity.ksefNips?.includes(nip)) {
      entity.ksefNips = [...(entity.ksefNips ?? []), nip]
      entities.addEntity(entity)
    }
    // Dates are local-midnight; the "to" end is pushed to end-of-day so an
    // invoice issued on the chosen last day is not silently excluded.
    const dateFrom = syncFrom.value ? new Date(`${syncFrom.value}T00:00:00`) : undefined
    const dateTo = syncTo.value ? new Date(`${syncTo.value}T23:59:59`) : undefined
    if (dateFrom && dateTo && dateFrom > dateTo) {
      throw new Error('Data "od" jest późniejsza niż data "do"')
    }
    await store.syncFromKsef(tokens.accessToken, { dateFrom, dateTo })
  } catch (e) {
    syncError.value = e instanceof Error ? e.message : 'Nieznany błąd'
  } finally {
    syncing.value = false
  }
}
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-4">
      <h1 class="text-xl font-semibold">Faktury</h1>
      <div class="flex items-center gap-2">
        <!-- NIP selector: known NIPs as buttons + manual input -->
        <button
          v-for="nip in auth.knownNips"
          :key="nip"
          @click="selectNip(nip)"
          class="px-3 py-2 rounded text-sm font-mono border"
          :class="auth.activeNip === nip
            ? 'border-amber-500 bg-amber-950/40 text-amber-400'
            : 'border-gray-700 text-gray-400 hover:border-gray-600'"
        >
          {{ nip }}
        </button>
        <input
          v-model="nipInput"
          placeholder="NIP (10 cyfr)"
          class="bg-gray-900 border border-gray-700 rounded px-3 py-2 text-sm w-36 font-mono text-gray-200 focus:border-amber-500 focus:outline-none"
          maxlength="10"
          @keyup.enter="startSync"
        />
        <button
          @click="showSyncRange = !showSyncRange"
          class="border border-gray-700 text-gray-400 px-2 py-2 rounded text-sm hover:bg-gray-800 hover:text-gray-200"
          :title="'Zakres dat synchronizacji'"
        >
          {{ showSyncRange ? '▴' : '▾' }} Zakres
        </button>
        <button
          @click="startSync"
          :disabled="syncing"
          class="border border-amber-600 text-amber-400 px-4 py-2 rounded text-sm hover:bg-amber-950/40 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {{ syncing ? 'Synchronizacja...' : 'Synchronizuj z KSeF' }}
        </button>
      </div>
    </div>

    <div v-if="showSyncRange" class="mb-4 text-sm text-gray-400 border border-gray-800 rounded px-3 py-3 space-y-3">
      <!-- Calendar periods: granularity, then step through them. -->
      <div class="flex items-center gap-3 flex-wrap">
        <div class="flex rounded overflow-hidden border border-gray-700">
          <button v-for="g in GRANULARITIES" :key="g.value" @click="selectGranularity(g.value)"
            :class="['px-3 py-1 text-xs', granularity === g.value
              ? 'bg-amber-950/60 text-amber-400' : 'text-gray-400 hover:bg-gray-800']">
            {{ g.label }}
          </button>
        </div>
        <div class="flex items-center gap-1">
          <button @click="stepPeriod(-1)" title="Poprzedni okres"
            class="border border-gray-700 text-gray-300 px-2 py-1 rounded hover:bg-gray-800">◀</button>
          <button @click="applyRange(currentPeriod)"
            class="min-w-36 text-center border border-gray-700 text-gray-200 px-3 py-1 rounded hover:bg-gray-800">
            {{ currentPeriod.label }}
          </button>
          <button @click="stepPeriod(1)" title="Następny okres"
            class="border border-gray-700 text-gray-300 px-2 py-1 rounded hover:bg-gray-800">▶</button>
        </div>
        <!-- Rolling windows are not calendar-aligned, so stepping cannot express them. -->
        <button @click="applyRolling(3)"
          class="text-xs border border-gray-700 text-gray-400 px-2 py-1 rounded hover:bg-gray-800 hover:text-gray-200">
          ostatnie 3 mies.
        </button>
        <button @click="applyRolling(12)"
          class="text-xs border border-gray-700 text-gray-400 px-2 py-1 rounded hover:bg-gray-800 hover:text-gray-200">
          ostatnie 12 mies.
        </button>
      </div>

      <div class="flex items-center gap-3 flex-wrap">
        <label class="flex items-center gap-1.5">
          Od
          <input type="date" v-model="syncFrom"
            class="bg-gray-900 border border-gray-700 rounded px-2 py-1 text-gray-200 focus:border-amber-500 focus:outline-none" />
        </label>
        <label class="flex items-center gap-1.5">
          Do
          <input type="date" v-model="syncTo"
            class="bg-gray-900 border border-gray-700 rounded px-2 py-1 text-gray-200 focus:border-amber-500 focus:outline-none" />
        </label>
        <button v-if="syncFrom || syncTo" @click="clearRange"
          class="text-gray-500 hover:text-gray-300 underline text-xs">wyczyść</button>

        <!-- The 20-an-hour limit is otherwise something you learn by hitting it. -->
        <span v-if="estimatedRequests !== null" class="text-xs"
          :class="estimatedRequests > 8 ? 'text-amber-400' : 'text-gray-500'">
          ≈ {{ estimatedRequests }} zapytań do KSeF (limit 20/godz.)
        </span>
        <span v-else class="text-xs text-gray-600">
          Puste = od ostatniej synchronizacji. Pobiera faktury wystawione i otrzymane.
        </span>
      </div>
    </div>

    <div v-if="store.syncProgress" class="bg-amber-950/40 text-amber-400 text-sm px-3 py-2 rounded mb-4">
      {{ store.syncProgress }}
    </div>

    <div v-if="syncError" class="bg-red-950/40 text-red-400 text-sm px-3 py-2 rounded mb-4">
      {{ syncError }}
    </div>

    <div class="flex items-center gap-2 mb-4 border-b border-gray-700">
      <button
        @click="tab = 'invoices'; store.direction = 'buyer'"
        :class="['px-4 py-2 text-sm border-b-2 -mb-px', tab === 'invoices' && store.direction === 'buyer'
          ? 'border-amber-500 text-amber-400'
          : 'border-transparent text-gray-500 hover:text-gray-300']"
      >
        Zobowiązania <span class="text-xs text-gray-600">({{ store.counts.payable }})</span>
      </button>
      <button
        @click="tab = 'invoices'; store.direction = 'seller'"
        :class="['px-4 py-2 text-sm border-b-2 -mb-px', tab === 'invoices' && store.direction === 'seller'
          ? 'border-amber-500 text-amber-400'
          : 'border-transparent text-gray-500 hover:text-gray-300']"
      >
        Należności <span class="text-xs text-gray-600">({{ store.counts.receivable }})</span>
      </button>
      <button
        @click="tab = 'drafts'"
        :class="['px-4 py-2 text-sm border-b-2 -mb-px', tab === 'drafts'
          ? 'border-amber-500 text-amber-400'
          : 'border-transparent text-gray-500 hover:text-gray-300']"
      >
        Szkice <span class="text-xs text-gray-600">({{ drafts.count }})</span>
      </button>
    </div>

    <DraftsPanel v-if="tab === 'drafts'" />

    <template v-else>
    <div class="flex items-center gap-4 mb-4 text-sm text-gray-400">
      <label class="flex items-center gap-1.5">
        <input type="checkbox" v-model="store.showPaid" />
        {{ store.direction === 'seller' ? 'Pokaż zapłacone' : 'Pokaż opłacone' }}
      </label>
      <label class="flex items-center gap-1.5">
        <input type="checkbox" v-model="store.showIgnored" />
        Pokaż ignorowane
      </label>
      <button @click="selectUnpaid" class="border border-gray-600 text-gray-400 px-3 py-1.5 rounded text-sm hover:bg-gray-800 hover:text-gray-200">
        Zaznacz nieopłacone
      </button>
    </div>

    <div v-if="store.decryptError" class="bg-red-950/40 text-red-400 text-sm px-3 py-2 rounded mb-4">
      {{ store.decryptError }}
    </div>

    <!-- Action bar -->
    <div v-if="selectedRefs.size > 0" class="sticky top-0 z-10 bg-gray-900 border border-gray-700 rounded px-4 py-3 mb-4 flex items-center gap-3 flex-wrap">
      <span class="text-sm text-gray-400">Zaznaczono: {{ selectedRefs.size }}</span>
      <button @click="bulkAction({ ignored: true })" :disabled="bulkActionLoading"
        class="border border-gray-600 text-gray-300 px-3 py-1.5 rounded text-sm hover:bg-gray-800 disabled:opacity-50">
        Ignoruj
      </button>
      <button @click="bulkAction({ paid: true })" :disabled="bulkActionLoading"
        class="border border-gray-600 text-gray-300 px-3 py-1.5 rounded text-sm hover:bg-gray-800 disabled:opacity-50">
        {{ store.direction === 'seller' ? 'Zapłacone' : 'Opłacone' }}
      </button>
      <!-- Transfers only make sense for money we owe. -->
      <button v-if="store.direction === 'buyer'" @click="handleGenerate"
        :disabled="bulkActionLoading || anySelectedMissingAccount"
        class="border border-amber-600 text-amber-400 px-3 py-1.5 rounded text-sm hover:bg-amber-950/40 disabled:opacity-50 disabled:cursor-not-allowed"
        :title="anySelectedMissingAccount ? 'Odznacz faktury bez numeru konta' : ''">
        Generuj koszyk przelewów
      </button>
      <span v-if="store.direction === 'buyer' && anySelectedMissingAccount" class="text-red-400 text-xs">
        Odznacz faktury bez numeru konta
      </span>
      <span v-if="bulkActionError" class="text-red-400 text-xs">{{ bulkActionError }}</span>
    </div>

    <!-- Bank account prompt -->
    <div v-if="showBankAccountPrompt" class="border border-amber-600 rounded px-4 py-3 mb-4 bg-amber-950/30">
      <p class="text-sm text-gray-300 mb-2">Podaj numer konta nadawcy dla NIP {{ auth.activeNip }}:</p>
      <div class="flex items-center gap-2">
        <input v-model="bankAccountInput" placeholder="26-cyfrowy numer konta"
          @keyup.enter="saveBankAccountAndGenerate"
          class="bg-gray-900 border border-gray-700 rounded px-3 py-2 text-sm font-mono w-72 text-gray-200 focus:border-amber-500 focus:outline-none"
          maxlength="32" />
        <button @click="saveBankAccountAndGenerate"
          class="border border-amber-600 text-amber-400 px-3 py-2 rounded text-sm hover:bg-amber-950/40">
          Zapisz i generuj
        </button>
        <button @click="showBankAccountPrompt = false"
          class="text-gray-500 text-sm hover:text-gray-300">
          Anuluj
        </button>
      </div>
    </div>

    <div v-if="!auth.activeNip" class="text-gray-500 text-sm">
      Wybierz NIP lub zsynchronizuj dane z KSeF, aby zobaczyć faktury.
    </div>

    <div v-else-if="store.loading" class="text-gray-500 text-sm">
      Wczytywanie faktur...
    </div>

    <div v-else-if="filteredInvoices.length === 0" class="text-gray-500 text-sm">
      Brak faktur do wyświetlenia. Zsynchronizuj dane z KSeF, aby zobaczyć faktury.
    </div>

    <table v-else class="w-full text-sm">
      <thead>
        <tr class="border-b border-gray-700 text-left text-gray-500">
          <th class="py-2 px-2 w-8" @click.stop>
            <input type="checkbox" :checked="allVisibleSelected" @change="toggleSelectAll" />
          </th>
          <th @click="toggleSort('issue_date')" class="py-2 px-2 cursor-pointer select-none">
            Data wystawienia{{ sortIndicator('issue_date') }}
          </th>
          <th class="py-2 px-2">Numer</th>
          <th @click="toggleSort('seller_name')" class="py-2 px-2 cursor-pointer select-none">
            Sprzedawca{{ sortIndicator('seller_name') }}
          </th>
          <th @click="toggleSort('gross_amount')" class="py-2 px-2 text-right cursor-pointer select-none">
            Kwota brutto{{ sortIndicator('gross_amount') }}
          </th>
          <th class="py-2 px-2 text-right">Do zapłaty</th>
          <th class="py-2 px-2">Termin płatności</th>
          <th class="py-2 px-2 text-center">Opłacona</th>
          <th class="py-2 px-2 text-center">Ignorowana</th>
        </tr>
      </thead>
      <tbody>
        <template v-for="inv in filteredInvoices" :key="inv.ksef_ref">
          <tr
            @click="toggleExpand(inv)"
            class="border-b border-gray-800 hover:bg-gray-900 cursor-pointer"
            :class="{ 'opacity-40': inv.ignored, 'text-gray-600': inv.paid }"
          >
            <td class="py-2 px-2 text-center" @click.stop>
              <input type="checkbox" :checked="selectedRefs.has(inv.ksef_ref)" @change="toggleSelect(inv)" />
            </td>
            <td class="py-2 px-2">{{ inv.issue_date }}</td>
            <td class="py-2 px-2 font-mono text-xs">
              <div class="flex items-center gap-1.5 flex-wrap">
                <span>{{ inv.invoice_number }}</span>
                <span
                  v-if="inv.has_corrections"
                  class="text-amber-400 border border-amber-600/60 rounded px-1.5 py-0.5 text-[10px] font-sans"
                  :title="'Liczba korekt: ' + inv.corrections.length"
                >
                  KOR ×{{ inv.corrections.length }}
                </span>
                <span
                  v-if="inv.paid_mismatch || inv.ignored_mismatch"
                  class="text-red-400 font-sans"
                  title="Korekta nieodznaczona zgodnie z fakturą"
                >⚠</span>
                <span
                  v-if="inv.is_orphan_correction"
                  class="text-gray-400 border border-gray-600 rounded px-1.5 py-0.5 text-[10px] font-sans"
                  :title="'Korekta faktury ' + (inv.corrects_invoice_number ?? '') + ' z dnia ' + (inv.corrects_issue_date ?? '?')"
                >
                  Korekta do {{ inv.corrects_invoice_number ?? '?' }}
                </span>
                <span
                  v-if="inv.invoice_type && inv.invoice_type !== 'VAT' && !inv.is_orphan_correction"
                  class="text-gray-500 text-[10px] font-sans"
                >{{ inv.invoice_type }}</span>
              </div>
            </td>
            <td class="py-2 px-2">
              <div class="flex items-center gap-1">
                <span>{{ inv.seller_name }}</span>
                <span v-if="!inv.bank_account" class="text-red-500 text-xs font-bold" title="Brak numeru konta bankowego">!</span>
              </div>
              <div class="text-xs text-gray-500">{{ inv.seller_nip }}</div>
            </td>
            <td class="py-2 px-2 text-right font-mono whitespace-nowrap">
              {{ formatAmount(inv.gross_amount) }}&nbsp;{{ inv.currency }}
            </td>
            <td class="py-2 px-2 text-right font-mono whitespace-nowrap"
                :class="inv.payment_amount && inv.payment_amount !== inv.gross_amount ? 'text-amber-400' : 'text-gray-600'">
              {{ formatAmount(inv.payment_amount ?? inv.gross_amount) }}&nbsp;{{ inv.currency }}
            </td>
            <td class="py-2 px-2 whitespace-nowrap">{{ inv.due_date ?? '\u2014' }}</td>
            <td class="py-2 px-2 text-center" @click.stop>
              <input type="checkbox" :checked="inv.paid" @change="togglePaid(inv)" />
            </td>
            <td class="py-2 px-2 text-center" @click.stop>
              <input type="checkbox" :checked="inv.ignored" @change="toggleIgnored(inv)" />
            </td>
          </tr>
          <!-- Expanded detail row -->
          <tr v-if="expandedRef === inv.ksef_ref">
            <td colspan="9" class="bg-gray-900 px-4 py-3 border-b border-gray-800">
              <div class="grid grid-cols-2 gap-x-8 gap-y-2 text-sm max-w-lg mb-3">
                <div>
                  <span class="text-gray-500 text-xs">Nabywca</span>
                  <div>{{ inv.buyer_name }}</div>
                  <div class="text-xs text-gray-500">NIP {{ inv.buyer_nip }}</div>
                </div>
                <div>
                  <span class="text-gray-500 text-xs">Netto / VAT</span>
                  <div>{{ formatAmount(inv.net_amount) }} + {{ formatAmount(inv.vat_amount) }} {{ inv.currency }}</div>
                </div>
                <div>
                  <span class="text-gray-500 text-xs">Brutto</span>
                  <div class="font-mono whitespace-nowrap">{{ formatAmount(inv.gross_amount) }}&nbsp;{{ inv.currency }}</div>
                </div>
                <div>
                  <span class="text-gray-500 text-xs">Do zapłaty</span>
                  <div
                    class="font-mono whitespace-nowrap"
                    :class="inv.payment_amount && inv.payment_amount !== inv.gross_amount ? 'text-amber-400' : 'text-gray-600'"
                  >
                    {{ formatAmount(inv.payment_amount ?? inv.gross_amount) }}&nbsp;{{ inv.currency }}
                  </div>
                </div>
                <div v-if="inv.bank_account">
                  <span class="text-gray-500 text-xs">Konto bankowe</span>
                  <div class="font-mono text-xs">{{ inv.bank_account }}</div>
                </div>
                <div>
                  <span class="text-gray-500 text-xs">KSeF</span>
                  <div class="text-xs text-gray-500">{{ inv.ksef_ref }}</div>
                </div>
              </div>

              <!-- Corrections -->
              <div v-if="inv.has_corrections" class="mb-3">
                <div class="text-xs text-gray-500 mb-1">Korekty</div>
                <table class="w-full text-xs">
                  <thead>
                    <tr class="border-b border-gray-700 text-gray-500">
                      <th class="py-1 px-2 text-left">Numer</th>
                      <th class="py-1 px-2 text-left">Data</th>
                      <th class="py-1 px-2 text-left">Przyczyna</th>
                      <th class="py-1 px-2 text-right">Netto Δ</th>
                      <th class="py-1 px-2 text-right">VAT Δ</th>
                      <th class="py-1 px-2 text-right">Brutto Δ</th>
                      <th class="py-1 px-2 text-right">Do zapłaty Δ</th>
                      <th class="py-1 px-2 text-left">Konto</th>
                      <th class="py-1 px-2 text-center">Opłacona</th>
                      <th class="py-1 px-2 text-center">Ignor.</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="c in inv.corrections" :key="c.ksef_ref" class="border-b border-gray-800">
                      <td class="py-1 px-2 font-mono">{{ c.invoice_number }}</td>
                      <td class="py-1 px-2 whitespace-nowrap">{{ c.issue_date }}</td>
                      <td class="py-1 px-2">{{ c.correction_reason ?? '' }}</td>
                      <td class="py-1 px-2 text-right font-mono">{{ formatDelta(c.net_amount) }}</td>
                      <td class="py-1 px-2 text-right font-mono">{{ formatDelta(c.vat_amount) }}</td>
                      <td class="py-1 px-2 text-right font-mono">{{ formatDelta(c.gross_amount) }}</td>
                      <td class="py-1 px-2 text-right font-mono">{{ formatDelta(c.payment_amount ?? c.gross_amount) }}</td>
                      <td class="py-1 px-2 font-mono text-[10px]">{{ c.bank_account ?? '' }}</td>
                      <td class="py-1 px-2 text-center" @click.stop>
                        <input type="checkbox" :checked="c.paid" @change="toggleCorrectionPaid(c)" />
                      </td>
                      <td class="py-1 px-2 text-center" @click.stop>
                        <input type="checkbox" :checked="c.ignored" @change="toggleCorrectionIgnored(c)" />
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>

              <!-- Line items -->
              <table v-if="inv.line_items?.length" class="w-full text-xs mt-2 mb-3">
                <thead>
                  <tr class="border-b border-gray-700 text-gray-500">
                    <th class="py-1 px-2 text-left">Opis</th>
                    <th class="py-1 px-2 text-right">Ilość</th>
                    <th class="py-1 px-2 text-right">Cena jedn.</th>
                    <th class="py-1 px-2 text-right">Netto</th>
                    <th class="py-1 px-2 text-right">VAT</th>
                    <th class="py-1 px-2 text-right">Brutto</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(item, idx) in inv.line_items" :key="idx" class="border-b border-gray-800">
                    <td class="py-1 px-2">{{ item.description }}</td>
                    <td class="py-1 px-2 text-right font-mono">{{ item.quantity ?? '' }} {{ item.unit ?? '' }}</td>
                    <td class="py-1 px-2 text-right font-mono">{{ item.unit_price ? formatAmount(item.unit_price) : '' }}</td>
                    <td class="py-1 px-2 text-right font-mono">{{ formatAmount(item.net_amount) }}</td>
                    <td class="py-1 px-2 text-right">{{ item.vat_rate ?? '' }}{{ item.vat_rate && !isNaN(Number(item.vat_rate)) ? '%' : '' }}</td>
                    <td class="py-1 px-2 text-right font-mono">{{ lineItemGross(item.net_amount, item.vat_rate) }}</td>
                  </tr>
                </tbody>
              </table>

              <div class="flex items-center gap-4 text-xs" @click.stop>
                <button
                  @click="redownload(inv.ksef_ref)"
                  :disabled="redownloading"
                  class="border border-gray-600 text-gray-400 px-3 py-1 rounded hover:bg-gray-800 hover:text-gray-200 disabled:opacity-50"
                >
                  {{ redownloading ? 'Pobieranie...' : 'Pobierz ponownie z KSeF' }}
                </button>
                <button
                  @click="copyXml(inv.ksef_ref)"
                  class="border border-gray-600 text-gray-400 px-3 py-1 rounded hover:bg-gray-800 hover:text-gray-200"
                >
                  Kopiuj XML
                </button>
                <span v-if="redownloadError" class="text-red-400">{{ redownloadError }}</span>
              </div>
            </td>
          </tr>
        </template>
      </tbody>
    </table>
    </template>
  </div>
</template>
