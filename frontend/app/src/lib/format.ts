import { format as formatDateFns, formatDistanceToNow, parseISO } from "date-fns"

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

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "–"
  if (bytes < 1024) return `${bytes} B`
  const units = ["KB", "MB", "GB", "TB"]
  let v = bytes
  let i = -1
  do {
    v /= 1024
    i++
    // Step up on anything that would render as "1024.0" once rounded to one decimal.
  } while (v >= 1023.95 && i < units.length - 1)
  return `${v.toFixed(1)} ${units[i]}`
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "–"
  try {
    return formatDateFns(parseISO(iso), "yyyy-MM-dd HH:mm")
  } catch {
    return iso
  }
}

export function formatRelative(iso: string | null | undefined): string {
  if (!iso) return "–"
  try {
    return formatDistanceToNow(parseISO(iso), { addSuffix: true })
  } catch {
    return iso
  }
}

/** Human label for a snake_case identifier: "installed_capacity" -> "Installed Capacity". */
export function humanize(id: string): string {
  return id
    .split("_")
    .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : w))
    .join(" ")
}
