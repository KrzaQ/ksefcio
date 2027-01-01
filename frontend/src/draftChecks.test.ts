/**
 * Pre-flight checks for a draft.
 *
 * These are the last line of defence. KSeF validates structure and nothing else
 * — an invoice billing a VAT-exempt line while declaring it has none was
 * accepted by the test environment without complaint — and an accepted invoice
 * can only be corrected, never withdrawn. So a check that silently stops firing
 * costs a legally wrong document, which is why each one is pinned here.
 */
import { describe, expect, it } from 'vitest'

import { checkDraft, blockingFindings, statedTotal, validNip } from './draftChecks'
import type { InvoiceData } from './stores/invoices'

const OUR_NIP = '9910439312'
const BUYER_NIP = '9938949317'

function parsed(overrides: Partial<InvoiceData> = {}): InvoiceData {
  return {
    ksef_ref: 'draft-1',
    invoice_number: 'FV 1/2026',
    seller_name: 'Marek Wisniewski',
    seller_nip: OUR_NIP,
    buyer_name: 'Borowik Trading sp. z o.o.',
    buyer_nip: BUYER_NIP,
    issue_date: '2026-08-30',
    net_amount: '4000.00',
    vat_amount: '920.00',
    gross_amount: '4920.00',
    currency: 'PLN',
    line_items: [{ description: 'Uslugi', net_amount: '4000.00', vat_rate: '23' }],
    ...overrides,
  }
}

const CONTEXT = {
  issuedNumbers: ['FV 8/2026'],
  knownBuyerNips: [BUYER_NIP],
  today: new Date('2026-08-30T12:00:00'),
}

function codes(findings: { code: string }[]): string[] {
  return findings.map(f => f.code)
}

const PLAIN_XML = '<Faktura><Fa><Adnotacje><Zwolnienie><P_19N>1</P_19N></Zwolnienie></Adnotacje></Fa></Faktura>'
const EXEMPT_XML =
  '<Faktura><Fa><Adnotacje><Zwolnienie><P_19>1</P_19>' +
  '<P_19A>art. 43 ust. 1 pkt 36 ustawy o VAT</P_19A></Zwolnienie></Adnotacje></Fa></Faktura>'

describe('a clean invoice', () => {
  it('raises nothing that needs acknowledging', () => {
    const findings = checkDraft(PLAIN_XML, parsed(), CONTEXT)
    expect(blockingFindings(findings)).toEqual([])
  })
})

describe('VAT exemption', () => {
  const exemptLines = { line_items: [{ description: 'Najem', net_amount: '2500.00', vat_rate: 'zw' }] }

  it('flags an exempt line whose basis is missing', () => {
    // The exact document KSeF accepted without complaint.
    const findings = checkDraft(PLAIN_XML, parsed({ ...exemptLines, gross_amount: '2500.00' }), CONTEXT)
    expect(codes(findings)).toContain('exempt-without-basis')
    expect(blockingFindings(findings)).toHaveLength(1)
  })

  it('surfaces the basis when it is present, so it can be read', () => {
    const findings = checkDraft(EXEMPT_XML, parsed({ ...exemptLines, gross_amount: '2500.00' }), CONTEXT)
    expect(codes(findings)).toContain('exemption-basis')
    expect(findings.find(f => f.code === 'exemption-basis')!.message).toContain('art. 43 ust. 1 pkt 36')
    expect(blockingFindings(findings)).toEqual([])
  })

  it('flags a basis declared on an invoice with nothing exempt', () => {
    const findings = checkDraft(EXEMPT_XML, parsed(), CONTEXT)
    expect(codes(findings)).toContain('basis-without-exempt')
  })

  it('is not fooled by a namespace prefix', () => {
    const prefixed = EXEMPT_XML.replace(/<(\/?)([A-Z_]\w*)>/g, '<$1fa:$2>')
    const findings = checkDraft(prefixed, parsed({ ...exemptLines, gross_amount: '2500.00' }), CONTEXT)
    expect(codes(findings)).toContain('exemption-basis')
  })
})

describe('things KSeF will reject', () => {
  it('catches a reused invoice number before the round trip', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ invoice_number: 'FV 8/2026' }), CONTEXT)
    expect(codes(findings)).toContain('duplicate-number')
  })

  it('ignores whitespace when comparing numbers', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ invoice_number: ' FV 8/2026 ' }), CONTEXT)
    expect(codes(findings)).toContain('duplicate-number')
  })

  it('catches an issue date in the future', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ issue_date: '2026-09-01' }), CONTEXT)
    expect(codes(findings)).toContain('future-issue-date')
  })

  it('accepts an invoice issued today', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ issue_date: '2026-08-30' }), CONTEXT)
    expect(codes(findings)).not.toContain('future-issue-date')
  })

  it('catches a buyer NIP that fails its checksum', () => {
    // KSeF only verifies this in production, so nothing else would catch it.
    const findings = checkDraft(PLAIN_XML, parsed({ buyer_nip: '9938949371' }), CONTEXT)
    expect(codes(findings)).toContain('buyer-nip-checksum')
  })
})

describe('arithmetic', () => {
  it('flags a total that differs from the sum of the lines', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ gross_amount: '5000.00' }), CONTEXT)
    const finding = findings.find(f => f.code === 'total-mismatch')!
    expect(finding.message).toContain('80.00')
    // Legitimate when carrying a balance, so it must not block.
    expect(finding.severity).toBe('warning')
  })

  it('does not flag a total that matches', () => {
    expect(codes(checkDraft(PLAIN_XML, parsed(), CONTEXT))).not.toContain('total-mismatch')
  })

  it('tolerates rounding to the grosz', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ gross_amount: '4920.00' }), CONTEXT)
    expect(codes(findings)).not.toContain('total-mismatch')
  })

  it('says nothing when the lines cannot be totalled', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ line_items: undefined }), CONTEXT)
    expect(codes(findings)).not.toContain('total-mismatch')
  })

  it('adds the document\'s own net and tax', () => {
    expect(statedTotal(parsed({ net_amount: '100.00', vat_amount: '8.00' }))).toBe(108)
  })

  it('does not flag a gross-quoted invoice', () => {
    // Rent agreed at 3000.00 carries net 2439.02 and tax 560.98 computed "w
    // stu". Recomputing the tax forward from that net gives 2999.99, so the
    // check used to report a one-grosz discrepancy on every rent invoice —
    // the always-firing warning gross pricing existed to avoid.
    const findings = checkDraft(PLAIN_XML, parsed({
      net_amount: '2439.02', vat_amount: '560.98', gross_amount: '3000.00',
      line_items: [{ description: 'Najem', net_amount: '2439.02', vat_rate: '23' }],
    }), CONTEXT)
    expect(codes(findings)).not.toContain('total-mismatch')
  })

  it('still flags a genuine discrepancy', () => {
    const findings = checkDraft(PLAIN_XML, parsed({
      net_amount: '2439.02', vat_amount: '560.98', gross_amount: '3500.00',
    }), CONTEXT)
    const finding = findings.find(f => f.code === 'total-mismatch')!
    expect(finding.message).toContain('500.00')
  })

  it('says nothing when the document states no tax total', () => {
    expect(statedTotal(parsed({ vat_amount: undefined as unknown as string }))).toBeNull()
  })
})

describe('worth a second look', () => {
  it('notes a counterparty never invoiced before', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ buyer_nip: '9941452058' }), CONTEXT)
    expect(codes(findings)).toContain('new-counterparty')
    expect(findings.find(f => f.code === 'new-counterparty')!.severity).toBe('info')
  })

  it('stays quiet for a familiar counterparty', () => {
    expect(codes(checkDraft(PLAIN_XML, parsed(), CONTEXT))).not.toContain('new-counterparty')
  })

  it('notes a payment term with nowhere to pay', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ due_date: '2026-09-13' }), CONTEXT)
    expect(codes(findings)).toContain('no-bank-account')
  })
})

describe('validNip', () => {
  it.each(['9910439312', '9938949317', '9941452058'])('accepts %s', (nip) => {
    expect(validNip(nip)).toBe(true)
  })

  it.each(['9938949371', '1234567890', '123', '', 'abcdefghij'])('rejects %s', (nip) => {
    expect(validNip(nip)).toBe(false)
  })
})

describe('payment method and the account check', () => {
  const cash = PLAIN_XML.replace('<Fa>', '<Fa><Platnosc><FormaPlatnosci>1</FormaPlatnosci></Platnosc>')
  const transfer = PLAIN_XML.replace('<Fa>', '<Fa><Platnosc><FormaPlatnosci>6</FormaPlatnosci></Platnosc>')

  it('does not ask a cash invoice for a bank account', () => {
    // Cash has nowhere to pay. Warning here would fire on every such invoice,
    // and a finding that always fires is one that gets ignored.
    const findings = checkDraft(cash, parsed({ due_date: '2026-09-15' }), CONTEXT)
    expect(codes(findings)).not.toContain('no-bank-account')
  })

  it('still asks a transfer invoice for one', () => {
    const findings = checkDraft(transfer, parsed({ due_date: '2026-09-15' }), CONTEXT)
    expect(codes(findings)).toContain('no-bank-account')
  })

  it('asks when the payment method is not stated at all', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ due_date: '2026-09-15' }), CONTEXT)
    expect(codes(findings)).toContain('no-bank-account')
  })

  it('stays quiet when a transfer invoice has an account', () => {
    const findings = checkDraft(transfer, parsed({
      due_date: '2026-09-15', bank_account: '61109010140000071219812874' }), CONTEXT)
    expect(codes(findings)).not.toContain('no-bank-account')
  })
})

describe('foreign currency', () => {
  // The amounts of an invoice KSeF accepted.
  const eur = {
    currency: 'EUR', net_amount: '750.00', vat_amount: '172.50', gross_amount: '922.50',
    exchange_rate: '4.4732', vat_amount_pln: '771.63',
  }
  const check = (overrides: Partial<InvoiceData>) =>
    codes(checkDraft(PLAIN_XML, parsed({ ...eur, ...overrides }), CONTEXT))

  it('raises nothing when the rate and the VAT in PLN agree', () => {
    expect(check({})).toEqual([])
  })

  it('blocks when the VAT in PLN is missing', () => {
    const findings = checkDraft(PLAIN_XML, parsed({ ...eur, vat_amount_pln: undefined }), CONTEXT)
    expect(blockingFindings(findings).map(f => f.code)).toEqual(['no-vat-in-pln'])
  })

  it('warns when the rate is missing, or does not give the stated amount', () => {
    expect(check({ exchange_rate: undefined })).toEqual(['no-exchange-rate'])
    expect(check({ vat_amount_pln: '717.63' })).toEqual(['vat-in-pln-mismatch'])
  })

  it('asks for neither when there is no VAT, or the invoice is in PLN', () => {
    const none = { exchange_rate: undefined, vat_amount_pln: undefined }
    expect(check({ ...none, vat_amount: '0.00', gross_amount: '750.00' })).toEqual([])
    expect(check({ ...none, currency: 'PLN' })).toEqual([])
  })
})
