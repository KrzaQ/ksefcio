/**
 * KSeF rate limiting.
 *
 * The API allows 8 requests/second. A sync issues (subject types x 3-month
 * chunks x pages) metadata requests back to back, so an unpaced burst trips the
 * limit on any realistic date range.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const apiFetch = vi.hoisted(() => vi.fn())
vi.mock('./api', () => ({ apiFetch }))

const { queryKsefInvoices } = await import('./ksef')

const FROM = new Date('2026-07-01T00:00:00Z')
const TO = new Date('2026-07-31T00:00:00Z')

function page(invoices: unknown[] = [], hasMore = false): Response {
  return new Response(JSON.stringify({ invoices, hasMore }), { status: 200 })
}

function tooManyRequests(): Response {
  return new Response(
    JSON.stringify({ status: { code: 429, description: 'Too Many Requests' } }),
    { status: 429 },
  )
}

/**
 * Run `fn` to completion, flushing the timers its retries/pacing wait on.
 *
 * The result is captured synchronously: awaiting the timer flush first would
 * leave a rejection unhandled for a tick, which Vitest reports as an error even
 * when the test goes on to assert on it.
 */
async function withTimers<T>(fn: () => Promise<T>): Promise<T> {
  const settled = fn().then(
    value => () => value,
    error => () => { throw error },
  )
  await vi.runAllTimersAsync()
  return (await settled)()
}

beforeEach(() => {
  apiFetch.mockReset()
  vi.useFakeTimers()
  // Advance well past any pacing gate left over from a previous test — the
  // interval tracker is module-level and outlives each case.
  vi.setSystemTime(new Date('2030-01-01T00:00:00Z'))
})

afterEach(() => {
  vi.useRealTimers()
})

describe('request pacing', () => {
  it('spaces successive requests so the burst stays under 8/s', async () => {
    const callTimes: number[] = []
    apiFetch.mockImplementation(() => {
      callTimes.push(Date.now())
      return Promise.resolve(page([]))
    })

    await withTimers(() =>
      queryKsefInvoices(
        'tok',
        new Date('2026-01-01T00:00:00Z'),
        new Date('2026-12-31T00:00:00Z'),
        ['Subject1', 'Subject2'],
      ),
    )

    expect(callTimes.length).toBeGreaterThan(4)
    for (let i = 1; i < callTimes.length; i++) {
      const gap = callTimes[i]! - callTimes[i - 1]!
      expect(gap, `gap between request ${i - 1} and ${i}`).toBeGreaterThanOrEqual(150)
    }
  })

  it('surfaces a 429 rather than retrying into the hourly budget', async () => {
    // KSeF also allows only 20 requests/hour. Retrying spends the very thing
    // that ran out, so the error passes through carrying KSeF's own advice
    // about when to come back.
    apiFetch.mockImplementation(() => Promise.resolve(tooManyRequests()))

    await expect(
      withTimers(() => queryKsefInvoices('tok', FROM, TO, ['Subject2'])),
    ).rejects.toThrow(/HTTP 429/)

    expect(apiFetch).toHaveBeenCalledTimes(1)
  })
})

describe('subject type handling', () => {
  it('queries each subject type and dedupes by KSeF number', async () => {
    const shared = { ksefNumber: 'K-1', invoiceNumber: 'FV 1/2026', currency: 'PLN' }
    // A fresh Response per call: a body can only be read once.
    apiFetch.mockImplementation(() => Promise.resolve(page([shared])))

    const result = await withTimers(() =>
      queryKsefInvoices('tok', FROM, TO, ['Subject1', 'Subject2']),
    )

    expect(apiFetch).toHaveBeenCalledTimes(2)
    expect(result).toHaveLength(1)
    expect(result[0]!.ksefNumber).toBe('K-1')
  })

  it('names the failing subject type in the error', async () => {
    apiFetch.mockImplementation(() => Promise.resolve(new Response('nope', { status: 500 })))

    await expect(
      withTimers(() => queryKsefInvoices('tok', FROM, TO, ['Subject1'])),
    ).rejects.toThrow(/Subject1/)
  })
})
