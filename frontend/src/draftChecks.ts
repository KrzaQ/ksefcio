/**
 * Pre-flight checks for a draft invoice.
 *
 * KSeF validates almost nothing beyond XML structure: no cross-field rules, no
 * arithmetic, no legal-completeness checks. It will happily accept an invoice
 * that bills a VAT-exempt line while formally declaring it has none — verified
 * against the test environment. And once accepted, an invoice cannot be
 * withdrawn, only corrected by a korekta that is itself a permanent record.
 *
 * So the only two things standing between a wrong invoice and a legal document
 * are the generator refusing to build one, and the human reading this screen.
 * These checks exist to make the second one possible: they surface what someone
 * would otherwise have to notice unaided, in raw XML, at the moment of clicking.
 *
 * Deliberately not a validator. Everything here is advisory except where KSeF
 * itself would certainly reject the document — the user is the authority on
 * their own invoice.
 */
import type { InvoiceData } from './stores/invoices'

export type CheckSeverity = 'error' | 'warning' | 'info'

export interface Finding {
  severity: CheckSeverity
  /** Stable identifier, for tests and for keying the list. */
  code: string
  message: string
  /** Why it matters, shown smaller. */
  detail?: string
}

export interface CheckContext {
  /** Invoice numbers already issued under this NIP. */
  issuedNumbers: string[]
  /** Buyer NIPs we have invoiced before, used to spot a first-time counterparty. */
  knownBuyerNips: string[]
  /** Injected so tests are not time-dependent. */
  today?: Date
}

const NIP_WEIGHTS = [6, 5, 7, 2, 3, 4, 5, 6, 7]

/** FA(3) payment codes that imply money moving to an account. 1 is cash, 3 a
 *  voucher — neither has anywhere to pay, so a missing account is correct. */
const PAYMENT_METHODS_NEEDING_ACCOUNT = new Set(['2', '4', '5', '6', '7'])

/** Whether a NIP passes its checksum, not merely its shape. */
export function validNip(nip: string): boolean {
  if (!/^\d{10}$/.test(nip)) return false
  const digits = [...nip].map(Number)
  const sum = NIP_WEIGHTS.reduce((acc, w, i) => acc + w * digits[i]!, 0) % 11
  return sum !== 10 && sum === digits[9]
}

function localName(tag: string): RegExp {
  // FA(3) documents are namespaced; the prefix may or may not be present.
  return new RegExp(`<(?:\\w+:)?${tag}>([^<]*)</(?:\\w+:)?${tag}>`)
}

function firstMatch(xml: string, tag: string): string | undefined {
  return localName(tag).exec(xml)?.[1]?.trim()
}

function money(value: string | undefined): number | null {
  if (value === undefined || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

/**
 * What the document's own net and tax totals add up to.
 *
 * Read from the document — the P_13 and P_14 sums the parser collects — rather
 * than recomputed from the lines. Recomputing gets gross-quoted invoices wrong:
 * rent agreed at 3000.00 carries net 2439.02 and tax 560.98 by the "w stu"
 * method, while multiplying that net by 23% gives 2999.99 — so the check would
 * report a one-grosz discrepancy on every such invoice, which is exactly the
 * always-firing warning gross pricing existed to avoid.
 */
export function statedTotal(parsed: InvoiceData): number | null {
  const net = money(parsed.net_amount)
  const vat = money(parsed.vat_amount)
  if (net === null || vat === null) return null
  return Math.round((net + vat) * 100) / 100
}

export function checkDraft(
  xml: string,
  parsed: InvoiceData,
  context: CheckContext,
): Finding[] {
  const findings: Finding[] = []
  const today = context.today ?? new Date()

  // --- VAT exemption ---------------------------------------------------
  // The case that proved KSeF checks nothing: both branches of Zwolnienie are
  // schema-valid, so an invoice can bill `zw` while declaring it has none.
  const hasExemptLine = parsed.line_items?.some(l => l.vat_rate === 'zw') ?? false
  const basis = firstMatch(xml, 'P_19A') ?? firstMatch(xml, 'P_19B') ?? firstMatch(xml, 'P_19C')
  const declaresNoExemption = /<(?:\w+:)?P_19N>/.test(xml)

  if (hasExemptLine && (!basis || declaresNoExemption)) {
    findings.push({
      severity: 'error',
      code: 'exempt-without-basis',
      message: 'Pozycja zwolniona z VAT bez podstawy prawnej zwolnienia',
      detail: 'Art. 106e ust. 1 pkt 19 wymaga wskazania przepisu. KSeF tego nie sprawdza.',
    })
  } else if (hasExemptLine && basis) {
    findings.push({
      severity: 'info',
      code: 'exemption-basis',
      message: `Podstawa zwolnienia: ${basis}`,
    })
  }
  if (!hasExemptLine && basis) {
    findings.push({
      severity: 'warning',
      code: 'basis-without-exempt',
      message: 'Podana podstawa zwolnienia, ale żadna pozycja nie jest zwolniona',
    })
  }

  // --- Things KSeF will certainly reject --------------------------------
  const number = parsed.invoice_number?.trim()
  if (number && context.issuedNumbers.some(n => n.trim() === number)) {
    findings.push({
      severity: 'error',
      code: 'duplicate-number',
      message: `Numer ${number} został już wystawiony`,
      detail: 'KSeF odrzuci fakturę jako duplikat (440).',
    })
  }

  if (parsed.issue_date) {
    const issued = new Date(`${parsed.issue_date}T00:00:00`)
    const endOfToday = new Date(today)
    endOfToday.setHours(23, 59, 59, 999)
    if (issued > endOfToday) {
      findings.push({
        severity: 'error',
        code: 'future-issue-date',
        message: `Data wystawienia ${parsed.issue_date} jest w przyszłości`,
        detail: 'KSeF odrzuca faktury wystawione później niż data przesłania.',
      })
    }
  }

  if (parsed.buyer_nip && !validNip(parsed.buyer_nip)) {
    findings.push({
      severity: 'error',
      code: 'buyer-nip-checksum',
      message: `NIP nabywcy ${parsed.buyer_nip} ma błędną sumę kontrolną`,
      detail: 'Prawdopodobnie literówka. KSeF sprawdza to tylko na produkcji.',
    })
  }

  // --- Arithmetic -------------------------------------------------------
  // P_15 may legitimately differ from the lines when carrying a prior balance,
  // so this is a prompt to confirm rather than a fault.
  const declared = money(parsed.gross_amount)
  const computed = statedTotal(parsed)
  if (declared !== null && computed !== null && Math.abs(declared - computed) >= 0.01) {
    const diff = (declared - computed).toFixed(2)
    findings.push({
      severity: 'warning',
      code: 'total-mismatch',
      message: `Kwota należności (${declared.toFixed(2)}) różni się od netto + VAT (${computed.toFixed(2)}) o ${diff}`,
      detail: 'Poprawne przy rozliczaniu wcześniejszych nadpłat lub niedopłat — potwierdź, że tak ma być.',
    })
  }

  // --- Foreign currency -------------------------------------------------
  // The schema has the rate and the PLN amount as optional, so KSeF accepts an
  // invoice without them.
  const vat = money(parsed.vat_amount)
  if (parsed.currency && parsed.currency !== 'PLN' && vat) {
    const vatPln = money(parsed.vat_amount_pln)
    const rate = money(parsed.exchange_rate)
    if (vatPln === null) {
      findings.push({
        severity: 'error',
        code: 'no-vat-in-pln',
        message: `Faktura w ${parsed.currency} bez kwoty VAT w złotych`,
        detail: 'Wymaga jej art. 106e ust. 11. KSeF tego nie sprawdza.',
      })
    }
    if (!parsed.exchange_rate) {
      findings.push({
        severity: 'warning',
        code: 'no-exchange-rate',
        message: `Faktura w ${parsed.currency} bez kursu waluty`,
      })
    }
    // Each of the up to four VAT rates is rounded on its own, so the sum can be
    // off by two grosze without anything being wrong.
    if (vatPln !== null && rate !== null && Math.abs(vatPln - vat * rate) > 0.021) {
      findings.push({
        severity: 'warning',
        code: 'vat-in-pln-mismatch',
        message: `VAT w złotych (${vatPln.toFixed(2)}) nie zgadza się z VAT × kurs (${(vat * rate).toFixed(2)})`,
      })
    }
  }

  // --- Worth a second look ----------------------------------------------
  if (parsed.buyer_nip && !context.knownBuyerNips.includes(parsed.buyer_nip)) {
    findings.push({
      severity: 'info',
      code: 'new-counterparty',
      message: `Pierwsza faktura dla NIP ${parsed.buyer_nip}`,
      detail: 'Sprawdź dane nabywcy — wcześniej nie wystawiano mu faktur.',
    })
  }

  // Only for payment methods that need somewhere to pay. Cash correctly has no
  // account, and warning about it on every such invoice would teach the reader
  // to skip these findings — which is the one thing this screen cannot afford,
  // since nothing downstream checks content at all.
  const paymentMethod = firstMatch(xml, 'FormaPlatnosci')
  const needsAccount = paymentMethod === undefined || PAYMENT_METHODS_NEEDING_ACCOUNT.has(paymentMethod)
  if (parsed.due_date && !parsed.bank_account && needsAccount) {
    findings.push({
      severity: 'warning',
      code: 'no-bank-account',
      message: 'Termin płatności podany bez numeru rachunku',
    })
  }

  return findings
}

/** Findings the user must acknowledge before the invoice can be issued. */
export function blockingFindings(findings: Finding[]): Finding[] {
  return findings.filter(f => f.severity === 'error')
}
