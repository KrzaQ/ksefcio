/**
 * Period arithmetic for the sync range picker.
 *
 * Stepping backwards across a year boundary and month lengths are where this
 * goes wrong, and it goes wrong silently: a range that is a day short simply
 * misses an invoice, and nothing downstream notices. The request estimate has to
 * track the real chunking for the same reason — an estimate that drifts is worse
 * than showing none, because it is the only visible sign of a 20-an-hour budget.
 */
import { describe, expect, it } from 'vitest'

import {
  countChunks,
  estimateRequests,
  periodRange,
  rollingRange,
  toDateInput,
} from './syncRange'

const NOW = new Date(2026, 8, 15, 12, 0, 0) // 15 September 2026

function span(r: { from: Date; to: Date }): string {
  return `${toDateInput(r.from)}..${toDateInput(r.to)}`
}

describe('months', () => {
  it('covers the current month end to end', () => {
    expect(span(periodRange('month', 0, NOW))).toBe('2026-09-01..2026-09-30')
  })

  it('steps back a month', () => {
    expect(span(periodRange('month', -1, NOW))).toBe('2026-08-01..2026-08-31')
  })

  it('steps back across the year boundary', () => {
    expect(span(periodRange('month', -9, NOW))).toBe('2025-12-01..2025-12-31')
  })

  it('steps forward across the year boundary', () => {
    expect(span(periodRange('month', 4, NOW))).toBe('2027-01-01..2027-01-31')
  })

  it('gets February right in a leap year', () => {
    const leap = new Date(2028, 1, 10)
    expect(span(periodRange('month', 0, leap))).toBe('2028-02-01..2028-02-29')
  })

  it('gets February right otherwise', () => {
    expect(span(periodRange('month', 0, new Date(2026, 1, 10)))).toBe('2026-02-01..2026-02-28')
  })

  it('labels the month in Polish', () => {
    expect(periodRange('month', 0, NOW).label.toLowerCase()).toContain('wrzesień')
  })
})

describe('quarters', () => {
  it('covers the quarter containing today', () => {
    // September is Q3.
    expect(span(periodRange('quarter', 0, NOW))).toBe('2026-07-01..2026-09-30')
  })

  it('steps back a quarter', () => {
    expect(span(periodRange('quarter', -1, NOW))).toBe('2026-04-01..2026-06-30')
  })

  it('steps back into the previous year', () => {
    // Q3 minus three is Q4 of the year before, not a negative month.
    expect(span(periodRange('quarter', -3, NOW))).toBe('2025-10-01..2025-12-31')
    expect(periodRange('quarter', -3, NOW).label).toBe('Q4 2025')
  })

  it('steps forward into the next year', () => {
    expect(span(periodRange('quarter', 2, NOW))).toBe('2027-01-01..2027-03-31')
  })

  it('labels the quarter', () => {
    expect(periodRange('quarter', 0, NOW).label).toBe('Q3 2026')
  })
})

describe('years', () => {
  it('covers a whole year', () => {
    expect(span(periodRange('year', 0, NOW))).toBe('2026-01-01..2026-12-31')
  })

  it('steps back', () => {
    expect(span(periodRange('year', -1, NOW))).toBe('2025-01-01..2025-12-31')
    expect(periodRange('year', -1, NOW).label).toBe('2025')
  })
})

describe('range boundaries', () => {
  it('ends at the last moment of the closing day', () => {
    // An invoice issued on the 30th must fall inside "September".
    const r = periodRange('month', 0, NOW)
    expect(r.to.getHours()).toBe(23)
    expect(r.to.getMinutes()).toBe(59)
  })

  it('starts at the first moment of the opening day', () => {
    const r = periodRange('month', 0, NOW)
    expect(r.from.getHours()).toBe(0)
  })
})

describe('rolling windows', () => {
  it('runs back from today, unaligned to any boundary', () => {
    expect(span(rollingRange(3, NOW))).toBe('2026-06-15..2026-09-15')
  })

  it('handles twelve months', () => {
    expect(span(rollingRange(12, NOW))).toBe('2025-09-15..2026-09-15')
  })
})

describe('request estimates', () => {
  it('counts one chunk for a month', () => {
    expect(countChunks(new Date(2026, 8, 1), new Date(2026, 8, 30))).toBe(1)
  })

  it('counts one chunk for a quarter', () => {
    expect(countChunks(new Date(2026, 6, 1), new Date(2026, 8, 30))).toBe(1)
  })

  it('counts four chunks for a year', () => {
    expect(countChunks(new Date(2026, 0, 1), new Date(2026, 11, 31))).toBe(4)
  })

  it('multiplies by the number of subject types', () => {
    // A year of both directions is eight of the twenty requests an hour allows.
    expect(estimateRequests(periodRange('year', 0, NOW), 2)).toBe(8)
    expect(estimateRequests(periodRange('month', 0, NOW), 2)).toBe(2)
  })

  it('does not run away on a 31st, where naive month arithmetic overflows', () => {
    // Adding three months to 31 January lands on 1 May unless the day is
    // clamped, which is the bug that produced an over-long chunk before.
    expect(countChunks(new Date(2026, 0, 31), new Date(2026, 11, 31))).toBe(4)
  })

  it('is zero for an empty or inverted range', () => {
    expect(countChunks(new Date(2026, 8, 30), new Date(2026, 8, 1))).toBe(0)
  })
})
