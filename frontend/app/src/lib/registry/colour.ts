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

/** The CSS named colours (level 4) as `name:hex`, so a record's "blue" parses like any hex colour (no DOM, this also runs in SSR). */
const NAMED = new Map(
  (
    "aliceblue:f0f8ff antiquewhite:faebd7 aqua:00ffff aquamarine:7fffd4 azure:f0ffff " +
    "beige:f5f5dc bisque:ffe4c4 black:000000 blanchedalmond:ffebcd blue:0000ff " +
    "blueviolet:8a2be2 brown:a52a2a burlywood:deb887 cadetblue:5f9ea0 chartreuse:7fff00 " +
    "chocolate:d2691e coral:ff7f50 cornflowerblue:6495ed cornsilk:fff8dc crimson:dc143c " +
    "cyan:00ffff darkblue:00008b darkcyan:008b8b darkgoldenrod:b8860b darkgray:a9a9a9 " +
    "darkgreen:006400 darkgrey:a9a9a9 darkkhaki:bdb76b darkmagenta:8b008b " +
    "darkolivegreen:556b2f darkorange:ff8c00 darkorchid:9932cc darkred:8b0000 " +
    "darksalmon:e9967a darkseagreen:8fbc8f darkslateblue:483d8b darkslategray:2f4f4f " +
    "darkslategrey:2f4f4f darkturquoise:00ced1 darkviolet:9400d3 deeppink:ff1493 " +
    "deepskyblue:00bfff dimgray:696969 dimgrey:696969 dodgerblue:1e90ff firebrick:b22222 " +
    "floralwhite:fffaf0 forestgreen:228b22 fuchsia:ff00ff gainsboro:dcdcdc ghostwhite:f8f8ff " +
    "gold:ffd700 goldenrod:daa520 gray:808080 green:008000 greenyellow:adff2f grey:808080 " +
    "honeydew:f0fff0 hotpink:ff69b4 indianred:cd5c5c indigo:4b0082 ivory:fffff0 khaki:f0e68c " +
    "lavender:e6e6fa lavenderblush:fff0f5 lawngreen:7cfc00 lemonchiffon:fffacd " +
    "lightblue:add8e6 lightcoral:f08080 lightcyan:e0ffff lightgoldenrodyellow:fafad2 " +
    "lightgray:d3d3d3 lightgreen:90ee90 lightgrey:d3d3d3 lightpink:ffb6c1 lightsalmon:ffa07a " +
    "lightseagreen:20b2aa lightskyblue:87cefa lightslategray:778899 lightslategrey:778899 " +
    "lightsteelblue:b0c4de lightyellow:ffffe0 lime:00ff00 limegreen:32cd32 linen:faf0e6 " +
    "magenta:ff00ff maroon:800000 mediumaquamarine:66cdaa mediumblue:0000cd " +
    "mediumorchid:ba55d3 mediumpurple:9370db mediumseagreen:3cb371 mediumslateblue:7b68ee " +
    "mediumspringgreen:00fa9a mediumturquoise:48d1cc mediumvioletred:c71585 " +
    "midnightblue:191970 mintcream:f5fffa mistyrose:ffe4e1 moccasin:ffe4b5 navajowhite:ffdead " +
    "navy:000080 oldlace:fdf5e6 olive:808000 olivedrab:6b8e23 orange:ffa500 orangered:ff4500 " +
    "orchid:da70d6 palegoldenrod:eee8aa palegreen:98fb98 paleturquoise:afeeee " +
    "palevioletred:db7093 papayawhip:ffefd5 peachpuff:ffdab9 peru:cd853f pink:ffc0cb " +
    "plum:dda0dd powderblue:b0e0e6 purple:800080 rebeccapurple:663399 red:ff0000 " +
    "rosybrown:bc8f8f royalblue:4169e1 saddlebrown:8b4513 salmon:fa8072 sandybrown:f4a460 " +
    "seagreen:2e8b57 seashell:fff5ee sienna:a0522d silver:c0c0c0 skyblue:87ceeb " +
    "slateblue:6a5acd slategray:708090 slategrey:708090 snow:fffafa springgreen:00ff7f " +
    "steelblue:4682b4 tan:d2b48c teal:008080 thistle:d8bfd8 tomato:ff6347 turquoise:40e0d0 " +
    "violet:ee82ee wheat:f5deb3 white:ffffff whitesmoke:f5f5f5 yellow:ffff00 " +
    "yellowgreen:9acd32 " +
    ""
  )
    .trim()
    .split(" ")
    .map((pair) => pair.split(":") as [string, string]),
)

/** `#rgb`, `#rrggbb`, `rgb()`, `hsl()` and CSS named colours; null for anything else (gradients). */
export function parseColor(color: string): Rgb | null {
  const lowered = color.trim().toLowerCase()
  const text = NAMED.has(lowered) ? `#${NAMED.get(lowered)}` : lowered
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

/** `color` with `share` (0 to 1) of `ground` mixed in; an unparseable colour passes through. */
export function mix(color: string, ground: string, share: number): string {
  const rgb = parseColor(color)
  const base = parseColor(ground)
  if (!rgb || !base) return color
  return toHex(rgb.map((v, i) => Math.round(v * (1 - share) + base[i] * share)) as Rgb)
}

/** WCAG relative luminance, 0 (black) to 1 (white). */
export function luminance(rgb: Rgb): number {
  const [r, g, b] = rgb.map((v) => {
    const c = v / 255
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** Relative luminance below which a colour is lifted on a dark ground (about 4:1 against the dark page). */
const DARK_LUMINANCE_FLOOR = 0.2
/** How far above the floor the darkest colours land: lifted luminance spans the floor to floor + this. */
const DARK_LUMINANCE_SPAN = 0.3
/** The most saturation a lift gives up, for a colour that starts black. */
const DARK_DESATURATION = 0.4

/**
 * `color` made legible on a dark ground. A luminance under `DARK_LUMINANCE_FLOOR`
 * is lifted onto `floor`..`floor + span` (monotone, hue kept), so a saturated
 * pure blue is lifted too, which an HSL lightness test would pass over. The
 * further a colour is lifted the more saturation it gives up, so two dark blues
 * that land at a similar lightness still differ in chroma. Lighter colours and
 * unparseable ones pass through.
 */
export function liftForDark(color: string): string {
  const rgb = parseColor(color)
  if (!rgb) return color
  const lum = luminance(rgb)
  if (lum >= DARK_LUMINANCE_FLOOR) return color
  const depth = 1 - lum / DARK_LUMINANCE_FLOOR
  const [h, s] = rgbToHsl(rgb)
  const sat = s * (1 - DARK_DESATURATION * depth)
  const target = DARK_LUMINANCE_FLOOR + DARK_LUMINANCE_SPAN * (lum / DARK_LUMINANCE_FLOOR)
  let [lo, hi] = [0, 1]
  for (let i = 0; i < 20; i++) {
    const mid = (lo + hi) / 2
    if (luminance(hslToRgb(h, sat, mid)) < target) lo = mid
    else hi = mid
  }
  return toHex(hslToRgb(h, sat, hi))
}

/** Luminance where near-black and white ink give equal WCAG contrast; above it dark ink reads better. */
const INK_CROSSOVER = 0.18

/** The ink that reads on `fill`: `dark` over a light fill, `light` over a dark one; null when the fill cannot be parsed. */
export function inkOn(fill: string, dark: string, light: string): string | null {
  const rgb = parseColor(fill)
  if (!rgb) return null
  return luminance(rgb) > INK_CROSSOVER ? dark : light
}

/** `color` darkened by `amount` (0 keeps it, 1 is black), hue kept; an unparseable colour passes through. */
export function shade(color: string, amount: number): string {
  const rgb = parseColor(color)
  if (!rgb) return color
  const keep = clamp(1 - amount, 0, 1)
  return toHex(rgb.map((v) => Math.round(v * keep)) as Rgb)
}

/** `color` at `alpha` as `rgba()`; an unparseable colour passes through. */
export function withAlpha(color: string, alpha: number): string {
  const rgb = parseColor(color)
  if (!rgb) return color
  return `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${clamp(alpha, 0, 1)})`
}
