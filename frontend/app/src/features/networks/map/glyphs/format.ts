/** Value formatting for the map's legend, hover and inspector. */

import { formatNumber } from "@/lib/format"

/** `value` at 3 significant digits, trimmed of float noise and trailing zeros. */
function significant(value: number, digits: number): string {
  if (value === 0) return "0"
  return Number(value.toPrecision(digits)).toString()
}

/** A unit based on M<suffix> scaled to M/G/T at 3 significant digits, rounding before the scale is picked so 999.6 reads as 1 G, not 1000 M. */
function formatMegaUnit(value: number, unit: string): string {
  const sign = value < 0 ? "-" : ""
  const abs = Number(Math.abs(value).toPrecision(3))
  const suffix = unit.slice(1)
  if (abs < 1000) return `${sign}${significant(abs, 3)} ${unit}`
  if (abs < 1_000_000) return `${sign}${significant(abs / 1000, 3)} G${suffix}`
  return `${sign}${significant(abs / 1_000_000, 3)} T${suffix}`
}

/** Currency in compact k/M/B notation at 3 significant digits, rounding before the scale is picked. */
function formatCurrency(value: number): string {
  const sign = value < 0 ? "-" : ""
  const abs = Number(Math.abs(value).toPrecision(3))
  if (abs < 1000) return `${sign}${significant(abs, 3)}`
  if (abs < 1_000_000) return `${sign}${significant(abs / 1000, 3)}k`
  if (abs < 1_000_000_000) return `${sign}${significant(abs / 1_000_000, 3)}M`
  return `${sign}${significant(abs / 1_000_000_000, 3)}B`
}

/** `value` rendered for its unit: MW/MWh style M/G/T scaling, compact currency, or a plain number plus the unit. */
export function formatValue(value: number, unit: string): string {
  if (unit === "MW" || unit === "MWh") return formatMegaUnit(value, unit)
  if (unit === "currency") return formatCurrency(value)
  return `${formatNumber(value)} ${unit}`
}
