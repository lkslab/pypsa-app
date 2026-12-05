import {
  differenceInCalendarDays,
  format as formatDateFns,
  formatDistanceToNow,
  parseISO,
} from "date-fns"

export function formatNumber(value: unknown, digits = 4): string {
  if (value === null || value === undefined || value === "") return "–"
  const n = typeof value === "number" ? value : Number(value)
  if (Number.isNaN(n)) return String(value)
  if (n === 0) return "0"
  const abs = Math.abs(n)
  if (Number.isInteger(n) && abs < 1e9) return n.toLocaleString("en-US")
  if (abs >= 1e6 || abs < 1e-3) return n.toExponential(2)
  return n.toLocaleString("en-US", { maximumSignificantDigits: digits })
}

/** Compact token count, e.g. 175,983 -> 175k, 5,100,000 -> 5.1M. Under 1000 stays exact. */
export function compactTokens(n: number): string {
  if (n < 1000) return String(n)
  if (n < 1_000_000) return `${Math.floor(n / 1000)}k`
  return `${Math.floor(n / 100_000) / 10}M`
}

/** Micro-units of the instance currency as two decimals followed by the currency code. */
export function formatMoney(micros: number, currency: string): string {
  const units = Math.round(Math.abs(micros) / 10_000) / 100
  const text = units.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
  const sign = micros < 0 && units > 0 ? "-" : ""
  return currency ? `${sign}${text} ${currency}` : `${sign}${text}`
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "–"
  if (bytes < 1024) return `${bytes} B`
  const units = ["KB", "MB", "GB", "TB"]
  let v = bytes
  let i = -1
  do {
    v /= 1024
    i++
    // Step up on anything that would render as "1024.0" once we round to one decimal.
  } while (v >= 1023.95 && i < units.length - 1)
  return `${v.toFixed(1)} ${units[i]}`
}

// Backend datetimes are naive UTC (no offset); parseISO would read them as local time,
// leaving every "created"/"last login" off by the viewer's UTC offset. Tag them UTC.
export function parseServerDate(iso: string): Date {
  const hasZone = /([zZ]|[+-]\d\d:?\d\d)$/.test(iso)
  return parseISO(hasZone ? iso : `${iso}Z`)
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "–"
  try {
    return formatDateFns(parseServerDate(iso), "yyyy-MM-dd HH:mm")
  } catch {
    return iso
  }
}

export function formatRelative(iso: string | null | undefined): string {
  if (!iso) return "–"
  try {
    return formatDistanceToNow(parseServerDate(iso), { addSuffix: true })
  } catch {
    return iso
  }
}

export type DateGroup = "Today" | "Yesterday" | "Previous 7 days" | "Older"

/** Buckets a server timestamp by age, for date-grouped lists. A future
 * timestamp (client clock behind the server) counts as today. */
export function relativeDateGroup(iso: string): DateGroup {
  const days = differenceInCalendarDays(new Date(), parseServerDate(iso))
  if (days <= 0) return "Today"
  if (days === 1) return "Yesterday"
  if (days <= 7) return "Previous 7 days"
  return "Older"
}

/** Calendar-day label for a grouped list, "Today", "Yesterday", or the day
 * as "MMM d", with the year appended ("MMM d, yyyy") outside the current
 * year. A future timestamp counts as today, as relativeDateGroup does. */
export function dayGroupLabel(iso: string): string {
  const date = parseServerDate(iso)
  const now = new Date()
  const days = differenceInCalendarDays(now, date)
  if (days <= 0) return "Today"
  if (days === 1) return "Yesterday"
  const sameYear = date.getFullYear() === now.getFullYear()
  return formatDateFns(date, sameYear ? "MMM d" : "MMM d, yyyy")
}

const RELATIVE_UNITS: [label: string, seconds: number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
]

/** Detailed age like "3 days, 4 hours ago", the two largest units, "just now" under a minute. */
export function formatRelativeDetailed(iso: string): string {
  const date = parseISO(iso)
  if (Number.isNaN(date.getTime())) return iso
  let seconds = Math.abs(Date.now() - date.getTime()) / 1000
  if (seconds < 60) return "just now"
  const parts: string[] = []
  for (const [label, size] of RELATIVE_UNITS) {
    if (parts.length === 2) break
    if (parts.length === 0 && seconds < size) continue
    const n = Math.floor(seconds / size)
    seconds -= n * size
    if (parts.length > 0 && n === 0) break
    parts.push(`${n} ${label}${n === 1 ? "" : "s"}`)
  }
  return `${parts.join(", ")} ago`
}

const DURATION_UNITS: [label: string, seconds: number][] = [
  ["d", 86400],
  ["h", 3600],
  ["m", 60],
  ["s", 1],
]

/**
 * Compact elapsed seconds like "4m 32s" or "3d 2h", the two largest units.
 * Under 10 seconds keeps one decimal ("1.2s") since whole seconds would read
 * as instantaneous; null/undefined mark missing data, negatives clamp to zero.
 */
export function formatSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "–"
  const total = Math.max(0, seconds)
  if (total < 10 && !Number.isInteger(total)) return `${total.toFixed(1)}s`
  let remaining = Math.floor(total)
  const parts: string[] = []
  for (const [label, size] of DURATION_UNITS) {
    if (parts.length === 2) break
    // Skip leading units that have not registered yet, but never seconds.
    if (parts.length === 0 && size > 1 && remaining < size) continue
    const n = Math.floor(remaining / size)
    remaining -= n * size
    if (parts.length > 0 && n === 0) break
    parts.push(`${n}${label}`)
  }
  return parts.join(" ")
}

/**
 * Elapsed time between two server timestamps, formatted through formatSeconds.
 * End defaults to now. Server timestamps are naive UTC, so this parses via
 * parseServerDate rather than local time, or a viewer off UTC reads the
 * elapsed skewed by their offset.
 */
export function formatDuration(startIso: string, endIso?: string | null): string {
  const start = parseServerDate(startIso)
  const end = endIso ? parseServerDate(endIso) : new Date()
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return "–"
  return formatSeconds((end.getTime() - start.getTime()) / 1000)
}

/**
 * Elapsed time as a colon clock: `m:ss` under an hour (`0:47`, `4:12`), `h:mm:ss`
 * from one hour (`1:03:09`). Seconds floored, end defaulting to now, an
 * unparseable date returning the dash placeholder as formatDuration does. Server
 * timestamps are naive UTC, so parse them as UTC (parseServerDate) rather than
 * local, or a viewer off UTC reads the elapsed skewed by their offset.
 */
export function formatClock(startIso: string, endIso?: string | null): string {
  const start = parseServerDate(startIso)
  const end = endIso ? parseServerDate(endIso) : new Date()
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return "–"
  const total = Math.max(0, Math.floor((end.getTime() - start.getTime()) / 1000))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  const pad = (n: number) => String(n).padStart(2, "0")
  return hours > 0 ? `${hours}:${pad(minutes)}:${pad(seconds)}` : `${minutes}:${pad(seconds)}`
}

/** Megabytes formatted through formatBytes, for job/rule memory figures. */
export function formatMb(mb: number | null | undefined): string {
  if (mb === null || mb === undefined) return "–"
  return formatBytes(mb * 1024 * 1024)
}

/** Whole percent of `total`, floored at 0 and capped at 100. */
export const percentOf = (done: number | null | undefined, total: number) =>
  Math.max(0, Math.min(100, Math.round(((done ?? 0) / total) * 100)))

/** Human label for a snake_case identifier: "installed_capacity" -> "Installed Capacity". */
export function humanize(id: string): string {
  return id
    .split("_")
    .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : w))
    .join(" ")
}
