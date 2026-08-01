/**
 * The draft review screen renders whatever parseInvoiceXml makes of the stored
 * XML — nothing is taken from what the agent claims about its own work. So the
 * thing worth testing is that a draft's XML parses into the fields the reviewer
 * actually reads before clicking accept.
 *
 * @vitest-environment jsdom
 */
import { existsSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

import { parseInvoiceXml } from './invoiceParser'

/**
 * The fixture lives at the repo root because the agent and step 4 want it too,
 * which puts it outside Vite's servable root — so no `?raw` import. happy-dom
 * also rewrites import.meta.url to an http URL, so walk up from cwd instead;
 * that works whether vitest is run from the repo root or from frontend/.
 */
function repoFile(relative: string): string {
  let dir = resolve(process.cwd())
  for (;;) {
    const candidate = join(dir, relative)
    if (existsSync(candidate)) return candidate
    const parent = dirname(dir)
    if (parent === dir) throw new Error(`could not locate ${relative} above ${process.cwd()}`)
    dir = parent
  }
}

const SAMPLE = readFileSync(repoFile('examples/sample-fa3.xml'), 'utf-8')

describe('draft rendering', () => {
  const parsed = parseInvoiceXml(SAMPLE, 'draft-1')

  it('reads FA(3) header fields the right way round', () => {
    // FA(2) and FA(3) swap P_1 and P_2. Getting this backwards puts a date in
    // the invoice-number column, which looks obviously wrong on screen but only
    // after someone has already been shown it.
    expect(parsed.invoice_number).toBe('FV 8/2026')
    expect(parsed.issue_date).toBe('2026-08-01')
  })

  it('reads both parties', () => {
    expect(parsed.seller_nip).toBe('9910439312')
    expect(parsed.seller_name).toContain('Marek Wisniewski')
    expect(parsed.buyer_nip).toBe('9938949317')
    expect(parsed.buyer_name).toBe('Borowik Trading sp. z o.o.')
  })

  it('reads the amounts and currency', () => {
    expect(parsed.net_amount).toBe('4000.00')
    expect(parsed.vat_amount).toBe('920.00')
    expect(parsed.gross_amount).toBe('4920.00')
    expect(parsed.currency).toBe('PLN')
  })

  it('reads payment terms', () => {
    expect(parsed.due_date).toBe('2026-08-15')
    expect(parsed.bank_account).toBe('61109010140000071219812874')
  })

  it('reads line items', () => {
    expect(parsed.line_items).toHaveLength(1)
    const item = parsed.line_items![0]!
    expect(item.description).toBe('Uslugi programistyczne - sierpien 2026')
    expect(item.net_amount).toBe('4000.00')
    expect(item.vat_rate).toBe('23')
  })

  it('is a plain VAT invoice, not a correction', () => {
    expect(parsed.invoice_type).toBe('VAT')
    expect(parsed.corrects_ksef_ref).toBeUndefined()
  })
})
