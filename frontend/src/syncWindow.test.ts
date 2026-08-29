/**
 * KSeF allows 20 metadata queries per hour. The sweep costs one request per
 * 3-month chunk per subject type, so a 12-month sweep of both directions is 8 of
 * them — three repeat syncs and you are locked out for the rest of the hour.
 * Resuming from the last sync is what keeps a routine sync down to two.
 */
import { describe, expect, it } from 'vitest'

import { resolveSyncWindow } from './stores/invoices'

const NOW = new Date('2026-08-04T12:00:00Z')

function monthsBetween(from: Date, to: Date): number {
  return (to.getTime() - from.getTime()) / (30 * 24 * 3600 * 1000)
}

describe('resolveSyncWindow', () => {
  it('sweeps 12 months on the first sync', () => {
    const { dateFrom, dateTo } = resolveSyncWindow({}, undefined, NOW)
    expect(dateTo).toEqual(NOW)
    expect(dateFrom.toISOString()).toBe('2025-08-04T12:00:00.000Z')
  })

  it('resumes from the last sync with a week of overlap', () => {
    const { dateFrom } = resolveSyncWindow({}, '2026-08-01T09:00:00Z', NOW)
    expect(dateFrom.toISOString()).toBe('2026-07-25T09:00:00.000Z')
  })

  it('keeps a routine resume inside a single 3-month chunk', () => {
    // The whole point: one chunk per subject type instead of four.
    const { dateFrom, dateTo } = resolveSyncWindow({}, '2026-08-01T09:00:00Z', NOW)
    expect(monthsBetween(dateFrom, dateTo)).toBeLessThan(3)
  })

  it('lets an explicit range override the watermark', () => {
    const explicit = new Date('2024-01-01T00:00:00Z')
    const { dateFrom } = resolveSyncWindow({ dateFrom: explicit }, '2026-08-01T09:00:00Z', NOW)
    expect(dateFrom).toEqual(explicit)
  })

  it('falls back to 12 months if the stored watermark is unparseable', () => {
    const { dateFrom } = resolveSyncWindow({}, 'not a date', NOW)
    expect(dateFrom.toISOString()).toBe('2025-08-04T12:00:00.000Z')
  })

  it('never produces an inverted range', () => {
    // A watermark in the future (clock skew, or an explicit earlier dateTo)
    // would otherwise yield dateFrom > dateTo, which KSeF rejects outright.
    const { dateFrom, dateTo } = resolveSyncWindow({}, '2027-01-01T00:00:00Z', NOW)
    expect(dateFrom.getTime()).toBeLessThan(dateTo.getTime())
  })
})
