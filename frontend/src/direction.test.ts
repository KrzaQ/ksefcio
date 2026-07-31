/**
 * Invoice direction on the browser side.
 *
 * The payment basket writes a file a bank executes. An invoice we issued has our
 * own bank account on it, so a transfer generated from one would move money to
 * ourselves under a title referencing a customer's invoice — plausible enough to
 * go unnoticed. Both the derivation rule and the refusal are pinned here.
 */
import { describe, expect, it } from 'vitest'

import { deriveRole, type DecryptedInvoice, type InvoiceData } from './stores/invoices'
import { generateTransferFiles, type TransferConfig } from './transferGenerator'

const OUR_NIP = '9910439312'
const THEIR_NIP = '9938949317'

function data(overrides: Partial<InvoiceData> = {}): InvoiceData {
  return {
    ksef_ref: 'REF-1',
    invoice_number: 'FV 1/2026',
    seller_name: 'Kontrahent',
    seller_nip: THEIR_NIP,
    buyer_name: 'Marek Wisniewski',
    buyer_nip: OUR_NIP,
    issue_date: '2026-04-01',
    net_amount: '100.00',
    vat_amount: '23.00',
    gross_amount: '123.00',
    currency: 'PLN',
    bank_account: '61109010140000071219812874',
    ...overrides,
  }
}

function invoice(overrides: Partial<InvoiceData> = {}): DecryptedInvoice {
  const d = data(overrides)
  return {
    ...d,
    id: 1,
    ignored: false,
    paid: false,
    role: deriveRole(d, OUR_NIP),
    created_at: '',
    updated_at: '',
  }
}

const CONFIG: TransferConfig = {
  senderAccount: '61109010140000071219812874',
  senderName: 'Marek Wisniewski',
  titleTemplate: '{their_id}',
} as TransferConfig

describe('deriveRole', () => {
  it('treats an invoice we issued as a receivable', () => {
    expect(deriveRole(data({ seller_nip: OUR_NIP }), OUR_NIP)).toBe('seller')
  })

  it('treats an invoice we received as a payable', () => {
    expect(deriveRole(data(), OUR_NIP)).toBe('buyer')
  })

  it.each([undefined, '', '   '])('defaults an unparseable seller (%s) to payable', (nip) => {
    // The pre-existing corpus predates roles; defaulting the other way would drop
    // invoices the user still owes money on out of the payables list entirely.
    expect(deriveRole(data({ seller_nip: nip as string }), OUR_NIP)).toBe('buyer')
  })

  it('ignores surrounding whitespace', () => {
    expect(deriveRole(data({ seller_nip: `  ${OUR_NIP} ` }), OUR_NIP)).toBe('seller')
  })
})

describe('generateTransferFiles', () => {
  it('generates transfers for invoices we received', () => {
    const files = generateTransferFiles([invoice()], CONFIG)
    expect(files).toHaveLength(1)
    expect(files[0]).toContain('FV 1/2026')
  })

  it('refuses to generate a transfer for an invoice we issued', () => {
    const issued = invoice({ seller_nip: OUR_NIP, invoice_number: 'FV 7/2026' })
    expect(() => generateTransferFiles([issued], CONFIG)).toThrow(/FV 7\/2026/)
  })

  it('refuses the whole batch if even one invoice is ours', () => {
    expect(() =>
      generateTransferFiles([invoice(), invoice({ seller_nip: OUR_NIP })], CONFIG),
    ).toThrow()
  })
})
