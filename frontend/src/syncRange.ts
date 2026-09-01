/**
 * Date ranges for KSeF sync.
 *
 * Two ways to choose one, because they answer different questions. Stepping
 * through calendar periods ("previous quarter", "last year") generalises: a
 * granularity plus an offset expresses every aligned range without a list of
 * presets to maintain. Rolling windows ("the last 3 months") cannot be expressed
 * that way at all, since they do not start on a boundary.
 *
 * Ranges here are inclusive of both ends: `to` is the last moment of the last
 * day, so an invoice issued on the closing date is not silently excluded.
 */

export type Granularity = 'month' | 'quarter' | 'year'

export interface SyncRange {
  from: Date
  to: Date
  /** Human label for the control, e.g. "wrzesień 2026" or "Q3 2026". */
  label: string
}

const MONTH_FORMAT = new Intl.DateTimeFormat('pl-PL', { month: 'long', year: 'numeric' })

function startOfDay(d: Date): Date {
  const copy = new Date(d)
  copy.setHours(0, 0, 0, 0)
  return copy
}

function endOfDay(d: Date): Date {
  const copy = new Date(d)
  copy.setHours(23, 59, 59, 999)
  return copy
}

/**
 * A calendar period, `offset` periods away from the one containing `now`.
 * 0 is the current period, -1 the previous, +1 the next.
 */
export function periodRange(granularity: Granularity, offset: number, now: Date): SyncRange {
  const year = now.getFullYear()

  if (granularity === 'year') {
    const y = year + offset
    return {
      from: startOfDay(new Date(y, 0, 1)),
      to: endOfDay(new Date(y, 11, 31)),
      label: String(y),
    }
  }

  if (granularity === 'quarter') {
    const quarterIndex = Math.floor(now.getMonth() / 3) + offset
    // Floor division, so a negative index rolls back into the previous year
    // rather than landing on a negative month.
    const y = year + Math.floor(quarterIndex / 4)
    const q = ((quarterIndex % 4) + 4) % 4
    return {
      from: startOfDay(new Date(y, q * 3, 1)),
      to: endOfDay(new Date(y, q * 3 + 3, 0)),
      label: `Q${q + 1} ${y}`,
    }
  }

  const monthIndex = now.getMonth() + offset
  const y = year + Math.floor(monthIndex / 12)
  const m = ((monthIndex % 12) + 12) % 12
  const from = startOfDay(new Date(y, m, 1))
  return {
    from,
    // Day 0 of the next month is the last day of this one, which also handles
    // February and leap years without a table.
    to: endOfDay(new Date(y, m + 1, 0)),
    label: MONTH_FORMAT.format(from),
  }
}

/** A rolling window ending today — not aligned to any calendar boundary. */
export function rollingRange(months: number, now: Date): SyncRange {
  const to = endOfDay(now)
  const from = new Date(now)
  from.setMonth(from.getMonth() - months)
  return {
    from: startOfDay(from),
    to,
    label: `ostatnie ${months} mies.`,
  }
}

/**
 * How many KSeF metadata requests syncing a range would cost.
 *
 * Worth showing: the budget is 20 an hour, a 3-month chunk costs one request per
 * subject type, and a year of both directions is eight of them. Without this the
 * limit is something you discover by being locked out for the rest of the hour.
 */
export function estimateRequests(range: SyncRange, subjectTypeCount: number): number {
  return countChunks(range.from, range.to) * subjectTypeCount
}

/**
 * Chunks the sync will split a range into. Mirrors ksef.ts's threeMonthChunks —
 * an estimate that drifts from the real chunking would be worse than none.
 */
export function countChunks(from: Date, to: Date): number {
  if (to <= from) return 0
  let count = 0
  const cursor = new Date(from)
  while (cursor < to && count < 1000) {
    count++
    const day = cursor.getDate()
    cursor.setDate(1)
    cursor.setMonth(cursor.getMonth() + 3)
    const lastDay = new Date(cursor.getFullYear(), cursor.getMonth() + 1, 0).getDate()
    cursor.setDate(Math.min(day, lastDay))
  }
  return count
}

/** `YYYY-MM-DD` for an `<input type="date">`, in local time rather than UTC. */
export function toDateInput(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}
