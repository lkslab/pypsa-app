import { readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

// DESIGN.md §8: the focus ring holds 3:1 against every surface it can sit on.
const CSS = readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), "..", "..", "index.css"),
  "utf8",
)
const SURFACES = ["background", "card", "popover", "muted", "accent", "sidebar"]
const SCHEMES = { ":root": /^:root\s*\{([^}]*)\}/m, ".dark": /^\.dark\s*\{([^}]*)\}/m }

type Rgb = [number, number, number]

function token(block: string, name: string): string {
  const m = new RegExp(`--${name}:\\s*([^;]+);`).exec(block)
  if (!m) throw new Error(`--${name} missing`)
  return m[1].trim()
}

/** Linear sRGB, clamped to 0..1, of an opaque `oklch(L C H)` value. */
function oklchToLinear(value: string): Rgb {
  const m = /^oklch\(\s*([\d.]+)(%?)\s+([\d.]+)\s+([\d.]+)\s*\)$/.exec(value)
  if (!m) throw new Error(`not an opaque oklch value: ${value}`)
  const L = Number(m[1]) / (m[2] ? 100 : 1)
  const C = Number(m[3])
  const h = (Number(m[4]) * Math.PI) / 180
  const a = C * Math.cos(h)
  const b = C * Math.sin(h)
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const mm = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3
  const rgb: Rgb = [
    4.0767416621 * l - 3.3077115913 * mm + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * mm - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * mm + 1.707614701 * s,
  ]
  return rgb.map((c) => Math.min(1, Math.max(0, c))) as Rgb
}

const luminance = ([r, g, b]: Rgb) => 0.2126 * r + 0.7152 * g + 0.0722 * b

function contrast(x: Rgb, y: Rgb): number {
  const [hi, lo] = [luminance(x), luminance(y)].sort((p, q) => q - p)
  return (hi + 0.05) / (lo + 0.05)
}

/** `fg` at `alpha` over `bg`, blended in linear light (how the issue's 1.66:1 was measured). */
function composite(fg: Rgb, bg: Rgb, alpha: number): Rgb {
  return fg.map((c, i) => alpha * c + (1 - alpha) * bg[i]) as Rgb
}

function block(scheme: keyof typeof SCHEMES): string {
  const m = SCHEMES[scheme].exec(CSS)
  if (!m) throw new Error(`${scheme} block missing from index.css`)
  return m[1]
}

describe("focus ring contrast", () => {
  const cases = (Object.keys(SCHEMES) as (keyof typeof SCHEMES)[]).flatMap((scheme) =>
    SURFACES.map((surface) => ({ scheme, surface })),
  )

  it.each(cases)("$scheme --ring vs --$surface is at least 3:1", ({ scheme, surface }) => {
    const css = block(scheme)
    const ratio = contrast(oklchToLinear(token(css, "ring")), oklchToLinear(token(css, surface)))
    expect(ratio).toBeGreaterThanOrEqual(3)
  })

  it("reproduces the measured light ratios: 1.66 at /50, 4.94 opaque", () => {
    const css = block(":root")
    const ring = oklchToLinear(token(css, "ring"))
    const bg = oklchToLinear(token(css, "background"))
    expect(contrast(composite(ring, bg, 0.5), bg)).toBeCloseTo(1.66, 1)
    expect(contrast(ring, bg)).toBeCloseTo(4.94, 1)
  })
})
