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

/** Whether the SI prefix of `unit` can move with a value's magnitude. */
export function isScalable(unit: string): boolean {
  return SCALABLE.test(unit.trim())
}

/** A unit as it is lettered: the record's `t_co2` reads "t CO₂". */
export function displayUnit(unit: string): string {
  return unit.replace(/_co2$/i, " CO₂")
}

/** The SI prefix step (0 for none, 1 for k, …) that puts `magnitude` between 1 and 1000 in `prefix` units. */
function prefixStep(magnitude: number, prefix: string): number {
  const exponent = EXPONENT[prefix] + Math.floor(Math.log10(magnitude))
  return Math.min(Math.max(Math.floor(exponent / 3), 0), PREFIXES.length - 1)
}

/**
 * One scale for a whole axis: the prefix that fits its largest magnitude, so
 * ticks read 20, 40, 60 under "Mt CO₂" rather than 2e7, 4e7, 6e7 under
 * "t_co2". `divisor` is what a value in the axis' own unit is divided by to
 * read in `unit`; both are the identity for a unit the prefix cannot move.
 */
export function axisScale(magnitude: number, unit: string | null | undefined): { divisor: number; unit: string } {
  const shown = unit ? displayUnit(unit) : ""
  const match = unit ? SCALABLE.exec(unit.trim()) : null
  if (!match || !Number.isFinite(magnitude) || magnitude <= 0) return { divisor: 1, unit: shown }
  const [, prefix, base, rest = ""] = match
  const step = prefixStep(magnitude, prefix)
  return { divisor: 10 ** (step * 3 - EXPONENT[prefix]), unit: displayUnit(`${PREFIXES[step]}${base}${rest}`) }
}

/** Word steps for a number whose unit takes no SI prefix (money, counts): 2.5e9 EUR reads 2.5 bn EUR. */
const WORD_STEPS: [number, string][] = [
  [1e12, "tn"],
  [1e9, "bn"],
  [1e6, "M"],
  [1e3, "k"],
]

/** `value` in word steps (`2.5 bn`), plain under a thousand. */
export function formatWords(value: number): string {
  const step = WORD_STEPS.find(([size]) => Math.abs(value) >= size * (1 - 5e-4))
  return step ? `${formatCompact(value / step[0])} ${step[1]}` : formatCompact(value)
}

/** A tick in word steps, for an axis whose unit no SI prefix moves: 20000 reads 20k, 2.5e9 reads 2.5bn. */
export function formatTickWords(value: number): string {
  const step = WORD_STEPS.find(([size]) => Math.abs(value) >= size * (1 - 5e-4))
  return step ? `${formatCompact(value / step[0])}${step[1]}` : formatCompact(value)
}

/**
 * `value unit`, the unit's SI prefix moved so the number reads between 1 and
 * 1000 where the unit allows it (`1234 MWh` -> `1.23 GWh`); another unit
 * (money) takes a word step instead (`2.5 bn EUR`).
 */
export function formatQuantity(value: number, unit: string | null | undefined): string {
  if (!Number.isFinite(value)) return ""
  const match = unit ? SCALABLE.exec(unit.trim()) : null
  if (!match || value === 0) return unit ? `${formatWords(value)} ${displayUnit(unit)}` : formatWords(value)
  const [, prefix, base, rest = ""] = match
  const step = prefixStep(Math.abs(value), prefix)
  const scaled = value / 10 ** (step * 3 - EXPONENT[prefix])
  return `${formatCompact(scaled)} ${displayUnit(`${PREFIXES[step]}${base}${rest}`)}`
}
