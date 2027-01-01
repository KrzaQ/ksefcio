import type { InvoiceData, LineItem } from './stores/invoices'

/** Parse FA(2) or FA(3) invoice XML into InvoiceData. */
export function parseInvoiceXml(xml: string, ksefRef: string): InvoiceData {
  const doc = new DOMParser().parseFromString(xml, 'application/xml')

  const parseError = doc.querySelector('parsererror')
  if (parseError) {
    throw new Error(`Invalid invoice XML for ${ksefRef}: ${parseError.textContent}`)
  }

  // Namespace-agnostic element lookup: getElementsByTagNameNS('*', localName)
  function find(parent: Element | Document, tagName: string): Element | null {
    return parent.getElementsByTagNameNS('*', tagName)[0] ?? null
  }

  function text(parent: Element | Document, tagName: string): string {
    return find(parent, tagName)?.textContent?.trim() ?? ''
  }

  /** Get text of a direct child element only (no deep search). */
  function childText(parent: Element, tagName: string): string {
    for (const child of parent.children) {
      if (child.localName === tagName) return child.textContent?.trim() ?? ''
    }
    return ''
  }

  // Detect FA variant: 2 or 3 (field mapping differs)
  const variant = parseInt(text(doc, 'WariantFormularza')) || 2

  /**
   * A party's registered address.
   *
   * `Adres` specifically, not `AdresKoresp` — parties may carry both, and the
   * registered one is what the invoice is issued to. Scoped to the party
   * element rather than searched document-wide, or the buyer would inherit the
   * seller's address whenever its own is absent.
   */
  function partyAddress(party: Element | null): {
    line1: string; line2: string; country: string
  } {
    const empty = { line1: '', line2: '', country: '' }
    if (!party) return empty
    let adres: Element | null = null
    for (const child of party.children) {
      if (child.localName === 'Adres') { adres = child; break }
    }
    if (!adres) return empty
    return {
      line1: childText(adres, 'AdresL1'),
      line2: childText(adres, 'AdresL2'),
      country: childText(adres, 'KodKraju'),
    }
  }

  // Seller (Podmiot1)
  const podmiot1 = find(doc, 'Podmiot1')
  let sellerNip = ''
  let sellerName = ''
  if (podmiot1) {
    sellerNip = text(podmiot1, 'NIP')
    sellerName = text(podmiot1, 'Nazwa')
      || `${text(podmiot1, 'ImiePierwsze')} ${text(podmiot1, 'Nazwisko')}`.trim()
  }
  const sellerAddress = partyAddress(podmiot1)

  // Buyer (Podmiot2)
  const podmiot2 = find(doc, 'Podmiot2')
  let buyerNip = ''
  let buyerName = ''
  if (podmiot2) {
    buyerNip = text(podmiot2, 'NIP')
    buyerName = text(podmiot2, 'Nazwa')
      || `${text(podmiot2, 'ImiePierwsze')} ${text(podmiot2, 'Nazwisko')}`.trim()
  }
  const buyerAddress = partyAddress(podmiot2)

  // Invoice header (Fa) — use childText to avoid hitting FaWiersz fields
  const fa = find(doc, 'Fa')
  let invoiceNumber: string
  let issueDate: string
  if (variant >= 3) {
    // FA(3): P_1 = issue date, P_2 = invoice number
    issueDate = fa ? childText(fa, 'P_1') : ''
    invoiceNumber = fa ? childText(fa, 'P_2') : ''
  } else {
    // FA(2): P_1 = invoice number, P_2 = issue date
    invoiceNumber = fa ? childText(fa, 'P_1') : ''
    issueDate = fa ? childText(fa, 'P_2') : ''
  }
  const currency = fa ? childText(fa, 'KodWaluty') || 'PLN' : 'PLN'
  const grossAmountRaw = fa ? childText(fa, 'P_15') : ''

  const invoiceType = fa ? childText(fa, 'RodzajFaktury') || undefined : undefined
  const correctionReason = fa ? childText(fa, 'PrzyczynaKorekty') || undefined : undefined
  const daneFaKorygowanej = fa ? find(fa, 'DaneFaKorygowanej') : null
  let correctsKsefRef: string | undefined
  let correctsInvoiceNumber: string | undefined
  let correctsIssueDate: string | undefined
  if (daneFaKorygowanej) {
    correctsKsefRef = childText(daneFaKorygowanej, 'NrKSeFFaKorygowanej') || undefined
    correctsInvoiceNumber = childText(daneFaKorygowanej, 'NrFaKorygowanej') || undefined
    correctsIssueDate = childText(daneFaKorygowanej, 'DataWystFaKorygowanej') || undefined
  }

  // Net and VAT totals — sum P_13_* and P_14_* across all VAT rates
  let netTotal = 0
  let vatTotal = 0
  if (fa) {
    // FA(3) uses P_13_6_1..P_13_6_3 + P_13_7..P_13_11; FA(2) uses P_13_1..P_13_11
    const netFields = ['P_13_1', 'P_13_2', 'P_13_3', 'P_13_4', 'P_13_5',
      'P_13_6', 'P_13_6_1', 'P_13_6_2', 'P_13_6_3',
      'P_13_7', 'P_13_8', 'P_13_9', 'P_13_10', 'P_13_11']
    const vatFields = ['P_14_1', 'P_14_2', 'P_14_3', 'P_14_4', 'P_14_5',
      'P_14_6', 'P_14_6_1', 'P_14_6_2', 'P_14_6_3',
      'P_14_7', 'P_14_8', 'P_14_9', 'P_14_10', 'P_14_11']
    for (const f of netFields) {
      const v = parseFloat(childText(fa, f))
      if (!isNaN(v)) netTotal += v
    }
    for (const f of vatFields) {
      const v = parseFloat(childText(fa, f))
      if (!isNaN(v)) vatTotal += v
    }
  }

  // P_14_1W..P_14_4W repeat the VAT in PLN when the invoice is in another
  // currency. They restate P_14_*, so they must never be added to vatTotal.
  let vatPln: number | undefined
  if (fa) {
    for (const f of ['P_14_1W', 'P_14_2W', 'P_14_3W', 'P_14_4W']) {
      const v = parseFloat(childText(fa, f))
      if (!isNaN(v)) vatPln = (vatPln ?? 0) + v
    }
  }

  // Settlement (Fa > Rozliczenie > DoZaplaty) — actual amount to pay, may differ from P_15
  const rozliczenie = fa ? find(fa, 'Rozliczenie') : null
  let paymentAmount: string | undefined
  if (rozliczenie) {
    const doZaplaty = childText(rozliczenie, 'DoZaplaty')
    if (doZaplaty) paymentAmount = doZaplaty
  }

  // Payment info (Fa > Platnosc)
  const platnosc = fa ? find(fa, 'Platnosc') : null
  let dueDate: string | undefined
  let bankAccount: string | undefined
  if (platnosc) {
    // FA(3): TerminPlatnosci is a complex element with Termin child
    // FA(2): TerminPlatnosci is a simple text element
    const terminEl = find(platnosc, 'TerminPlatnosci')
    if (terminEl) {
      const termin = childText(terminEl, 'Termin')
      dueDate = (termin || terminEl.textContent?.trim() || undefined) as string | undefined
      // Guard against textContent pulling in child element text
      if (dueDate && dueDate.length > 10) dueDate = termin || undefined
    }
    bankAccount = text(platnosc, 'NrRB') || undefined
  }

  // Line items (FaWiersz)
  const lineItems: LineItem[] = []
  const exchangeRates = new Set<string>()
  if (fa) {
    const rows = fa.getElementsByTagNameNS('*', 'FaWiersz')
    for (const row of rows) {
      const rate = childText(row as Element, 'KursWaluty')
      if (rate) exchangeRates.add(rate)
      lineItems.push({
        description: childText(row as Element, 'P_7'),
        unit: childText(row as Element, 'P_8A') || undefined,
        quantity: childText(row as Element, 'P_8B') || undefined,
        unit_price: childText(row as Element, 'P_9A') || childText(row as Element, 'P_9B') || undefined,
        net_amount: childText(row as Element, 'P_11') || childText(row as Element, 'P_11A') || '0',
        vat_rate: childText(row as Element, 'P_12') || undefined,
      })
    }
  }

  const grossAmount = grossAmountRaw || (netTotal + vatTotal).toFixed(2)

  return {
    ksef_ref: ksefRef,
    invoice_number: invoiceNumber,
    seller_name: sellerName,
    seller_nip: sellerNip,
    seller_address_line1: sellerAddress.line1 || undefined,
    seller_address_line2: sellerAddress.line2 || undefined,
    seller_country: sellerAddress.country || undefined,
    buyer_name: buyerName,
    buyer_nip: buyerNip,
    buyer_address_line1: buyerAddress.line1 || undefined,
    buyer_address_line2: buyerAddress.line2 || undefined,
    buyer_country: buyerAddress.country || undefined,
    issue_date: issueDate,
    net_amount: netTotal.toFixed(2),
    vat_amount: vatTotal.toFixed(2),
    gross_amount: grossAmount,
    currency,
    exchange_rate: [...exchangeRates].join(' / ') || undefined,
    vat_amount_pln: vatPln?.toFixed(2),
    payment_amount: paymentAmount,
    due_date: dueDate,
    bank_account: bankAccount,
    line_items: lineItems.length > 0 ? lineItems : undefined,
    invoice_type: invoiceType,
    correction_reason: correctionReason,
    corrects_ksef_ref: correctsKsefRef,
    corrects_invoice_number: correctsInvoiceNumber,
    corrects_issue_date: correctsIssueDate,
  }
}
