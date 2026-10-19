/**
 * Numbers as a chart label prints them: three significant digits, and a unit
 * whose SI prefix follows the magnitude (1,234,000 MWh is 1.23 TWh). Plain
 * module, no DOM, shared by the binding and the gallery renderer.
 */

const PREFIXES = ["", "k", "M", "G", "T", "P"] as const
const EXPONENT: Record<string, number> = { "": 0, k: 3, M: 6, G: 9, T: 12, P: 15 }
/** A unit made of an SI prefix and a scalable base (Wh, W, J, t), with anything after it (`_el`, `CO2`, `/a`) kept. */
const SCALABLE = /^([kMGTP]?)(Wh|W|J|t)(.*)$/

/** `value` with three significant digits and thousands separators. */
export function formatCompact(value: number): string {
  if (!Number.isFinite(value)) return ""
  if (value === 0) return "0"
  const abs = Math.abs(value)
  if (abs >= 1e15 || abs < 1e-3) return value.toExponential(2).replace(/\.?0+e/, "e").replace("e+", "e")
  return value.toLocaleString("en-US", { maximumSignificantDigits: 3 })
}

/**
 * `value unit`, the unit's SI prefix moved so the number reads between 1 and
 * 1000 where the unit allows it (`1234 MWh` -> `1.23 GWh`); other units keep
 * their number compact.
 */
export function formatQuantity(value: number, unit: string | null | undefined): string {
  if (!Number.isFinite(value)) return ""
  const match = unit ? SCALABLE.exec(unit.trim()) : null
  if (!match || value === 0) return unit ? `${formatCompact(value)} ${unit}` : formatCompact(value)
  const [, prefix, base, rest = ""] = match
  const exponent = EXPONENT[prefix] + Math.floor(Math.log10(Math.abs(value)))
  const step = Math.min(Math.max(Math.floor(exponent / 3), 0), PREFIXES.length - 1)
  const scaled = value / 10 ** (step * 3 - EXPONENT[prefix])
  return `${formatCompact(scaled)} ${PREFIXES[step]}${base}${rest}`
}
