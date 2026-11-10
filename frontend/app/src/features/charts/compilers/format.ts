/** The chart compilers' quantity formatter, mirroring `services/charts/quantity.py` (`tests/fixtures/quantities.json` keeps both equal). */

const PREFIXES = ["", "k", "M", "G", "T", "P"] as const
const EXPONENT: Record<string, number> = { "": 0, k: 3, M: 6, G: 9, T: 12, P: 15 }
const SCALABLE = /^([kMGTP]?)(Wh|W|J|t)(.*)$/
const WORD_STEPS: [number, string][] = [
  [1e12, "tn"],
  [1e9, "bn"],
  [1e6, "M"],
  [1e3, "k"],
]

/** `value` with three significant digits and thousands separators; exponent form at the extremes. */
export function formatNumber(value: number): string {
  if (!Number.isFinite(value)) return ""
  if (value === 0) return "0"
  const abs = Math.abs(value)
  if (abs >= 1e15 || abs < 1e-3)
    return value
      .toExponential(2)
      .replace(/\.?0+e/, "e")
      .replace("e+", "e")
  return value.toLocaleString("en-US", { maximumSignificantDigits: 3 })
}

/** A unit as it is lettered: `t_co2` reads `t CO₂`. */
export function displayUnit(unit: string): string {
  return unit.replace(/_co2$/i, " CO₂")
}

export interface AxisScale {
  /** What a value in the unit's own scale is divided by. */
  divisor: number
  /** The unit after scaling, as lettered. */
  unit: string
  format(value: number): string
}

/** One scale for an axis, from its largest magnitude. */
export function axisScale(maxAbs: number, unit: string | null | undefined): AxisScale {
  const done = (divisor: number, scaled: string): AxisScale => ({
    divisor,
    unit: scaled,
    format: (value) => formatNumber(value / divisor),
  })
  const trimmed = unit?.trim() ?? ""
  if (!trimmed) return done(1, "")
  const shown = displayUnit(trimmed)
  if (trimmed.includes("/") || !Number.isFinite(maxAbs) || maxAbs <= 0) return done(1, shown)
  const rounded = Number(maxAbs.toPrecision(3))
  const match = SCALABLE.exec(trimmed)
  if (match) {
    const [, prefix, base, rest = ""] = match
    const step = Math.min(
      Math.max(Math.floor((EXPONENT[prefix] + Math.floor(Math.log10(rounded))) / 3), 0),
      PREFIXES.length - 1,
    )
    return done(10 ** (step * 3 - EXPONENT[prefix]), displayUnit(`${PREFIXES[step]}${base}${rest}`))
  }
  const word = WORD_STEPS.find(([size]) => rounded >= size)
  return word ? done(word[0], `${word[1]} ${shown}`) : done(1, shown)
}

/** A value's number and unit, scaled for that one value; both empty when not finite. */
export function quantityParts(
  value: number,
  unit: string | null | undefined,
): { number: string; unit: string } {
  if (!Number.isFinite(value)) return { number: "", unit: "" }
  const scale = axisScale(Math.abs(value), unit)
  return { number: scale.format(value), unit: scale.unit }
}

/** `value unit`, scaled for that one value; the bare number without a unit. */
export function formatQuantity(value: number, unit: string | null | undefined): string {
  const parts = quantityParts(value, unit)
  return parts.unit ? `${parts.number} ${parts.unit}` : parts.number
}

/** A percent share as it is parenthesised: `(12.3%)`. */
export function formatShare(percent: number): string {
  if (!Number.isFinite(percent)) return ""
  return `(${percent.toFixed(1)}%)`
}
