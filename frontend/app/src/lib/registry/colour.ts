/** Colour maths for charts: parse the CSS forms the tokens and records carry, lift dark colours for a dark ground, pick a label ink. */

type Rgb = [number, number, number]

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

function hslToRgb(h: number, s: number, l: number): Rgb {
  const k = (n: number) => (n + h / 30) % 12
  const a = s * Math.min(l, 1 - l)
  const f = (n: number) => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)))
  return [Math.round(255 * f(0)), Math.round(255 * f(8)), Math.round(255 * f(4))]
}

function rgbToHsl([r, g, b]: Rgb): [number, number, number] {
  const [rn, gn, bn] = [r / 255, g / 255, b / 255]
  const max = Math.max(rn, gn, bn)
  const min = Math.min(rn, gn, bn)
  const l = (max + min) / 2
  if (max === min) return [0, 0, l]
  const d = max - min
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
  const h = max === rn ? (gn - bn) / d + (gn < bn ? 6 : 0) : max === gn ? (bn - rn) / d + 2 : (rn - gn) / d + 4
  return [h * 60, s, l]
}

/** `#rgb`, `#rrggbb`, `rgb()` and `hsl()` colours; null for anything else (named colours, gradients). */
export function parseColor(color: string): Rgb | null {
  const text = color.trim().toLowerCase()
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/.exec(text)
  if (hex) {
    const digits = hex[1].length === 3 ? [...hex[1]].map((c) => c + c).join("") : hex[1]
    return [0, 2, 4].map((i) => parseInt(digits.slice(i, i + 2), 16)) as Rgb
  }
  const fn = /^(rgb|hsl)a?\(\s*([\d.]+)\s*[, ]\s*([\d.]+)%?\s*[, ]\s*([\d.]+)%?/.exec(text)
  if (!fn) return null
  const [a, b, c] = [Number(fn[2]), Number(fn[3]), Number(fn[4])]
  if ([a, b, c].some(Number.isNaN)) return null
  if (fn[1] === "rgb") return [a, b, c].map((v) => clamp(Math.round(v), 0, 255)) as Rgb
  return hslToRgb(((a % 360) + 360) % 360, clamp(b / 100, 0, 1), clamp(c / 100, 0, 1))
}

const toHex = (rgb: Rgb) => `#${rgb.map((v) => v.toString(16).padStart(2, "0")).join("")}`

/** WCAG relative luminance, 0 (black) to 1 (white). */
export function luminance(rgb: Rgb): number {
  const [r, g, b] = rgb.map((v) => {
    const c = v / 255
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** HSL lightness below which a colour is lifted on a dark ground. */
const DARK_FLOOR = 0.45

/**
 * `color` made legible on a dark ground: a lightness under `DARK_FLOOR` is mapped
 * onto `DARK_FLOOR`..`DARK_FLOOR + 0.1` (monotone, hue and saturation kept);
 * lighter colours and unparseable ones pass through.
 */
export function liftForDark(color: string): string {
  const rgb = parseColor(color)
  if (!rgb) return color
  const [h, s, l] = rgbToHsl(rgb)
  if (l >= DARK_FLOOR) return color
  return toHex(hslToRgb(h, s, DARK_FLOOR + (l / DARK_FLOOR) * 0.1))
}

/** The ink that reads on `fill`: `dark` over a light fill, `light` over a dark one; null when the fill cannot be parsed. */
export function inkOn(fill: string, dark: string, light: string): string | null {
  const rgb = parseColor(fill)
  if (!rgb) return null
  return luminance(rgb) > 0.4 ? dark : light
}
