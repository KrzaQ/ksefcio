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


// --- Party addresses ---
//
// The address is on the document, nothing downstream validates it, and the
// review screen is the only place a wrong one can be caught — so it has to be
// extracted before it can be shown.

describe('party addresses', () => {
  const parsed = parseInvoiceXml(SAMPLE, 'draft-1')

  it('reads both parties addresses from the document', () => {
    expect(parsed.seller_address_line1).toBe('ul. Sosnowa 14/3')
    expect(parsed.seller_address_line2).toBe('30-215 Krakow')
    expect(parsed.seller_country).toBe('PL')
    expect(parsed.buyer_address_line1).toBe('ul. Lipowa 8')
    expect(parsed.buyer_address_line2).toBe('61-108 Poznan')
  })

  it('does not let one party inherit the others address', () => {
    // Scoped lookup, not a document-wide search: a buyer with no Adres must
    // come back empty rather than silently showing the seller's.
    const noBuyerAddress = SAMPLE.replace(
      /<Podmiot2>[\s\S]*?<\/Podmiot2>/,
      `<Podmiot2><DaneIdentyfikacyjne><NIP>9938949317</NIP><Nazwa>X</Nazwa></DaneIdentyfikacyjne><JST>2</JST><GV>2</GV></Podmiot2>`,
    )
    const p = parseInvoiceXml(noBuyerAddress, 'draft-2')
    expect(p.buyer_address_line1).toBeUndefined()
    expect(p.seller_address_line1).toBe('ul. Sosnowa 14/3')
  })

  it('prefers the registered address over a correspondence one', () => {
    // A party may carry both; the invoice was issued to the registered one.
    const withKoresp = SAMPLE.replace(
      '</Adres>\n    <!-- JST and GV are both required',
      '</Adres>\n    <AdresKoresp><KodKraju>PL</KodKraju><AdresL1>skrytka 5</AdresL1></AdresKoresp>\n    <!-- JST and GV are both required',
    )
    const p = parseInvoiceXml(withKoresp, 'draft-3')
    expect(p.buyer_address_line1).toBe('ul. Lipowa 8')
  })
})

describe('foreign currency', () => {
  const eurXml = SAMPLE
    .replace('<KodWaluty>PLN<', '<KodWaluty>EUR<')
    .replace('</P_14_1>', '</P_14_1><P_14_1W>4115.34</P_14_1W>')
    .replace('</P_12>', '</P_12><KursWaluty>4.4732</KursWaluty>')

  it('reads the rate and the VAT in PLN', () => {
    const eur = parseInvoiceXml(eurXml, 'draft-1')
    expect(eur.currency).toBe('EUR')
    expect(eur.exchange_rate).toBe('4.4732')
    expect(eur.vat_amount_pln).toBe('4115.34')
  })

  it('does not count the VAT in PLN as more VAT', () => {
    expect(parseInvoiceXml(eurXml, 'draft-1').vat_amount).toBe('920.00')
  })

  it('leaves both out of a PLN invoice', () => {
    const pln = parseInvoiceXml(SAMPLE, 'draft-1')
    expect(pln.exchange_rate).toBeUndefined()
    expect(pln.vat_amount_pln).toBeUndefined()
  })
})
