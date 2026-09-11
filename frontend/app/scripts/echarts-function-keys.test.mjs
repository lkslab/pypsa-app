import { describe, expect, it, beforeAll } from "vitest"

import { formatOutput, generateKeys } from "./echarts-function-keys.mjs"

// Shared across both describe blocks below: the compiler API spawns and
// blocks on a native subprocess per `generateKeys()` call, so anything that
// doesn't specifically need a *fresh* run (unlike the byte-stability check)
// reuses this one.
/** @type {{ echarts: string, keys: string[] }} */
let result

beforeAll(() => {
  result = generateKeys()
}, 30000)

describe("generateKeys", () => {
  it("includes tooltip.valueFormatter (function-only across every constituent)", () => {
    expect(result.keys).toContain("tooltip.valueFormatter")
  })

  it("excludes tooltip.formatter (a string member is allowed there too)", () => {
    expect(result.keys).not.toContain("tooltip.formatter")
  })

  it("includes series[].renderItem, present on the custom series kind", () => {
    expect(result.keys).toContain("series[].renderItem")
  })

  it("excludes series[].symbolSize (a number member)", () => {
    expect(result.keys).not.toContain("series[].symbolSize")
  })

  it("includes graphic.onclick, a function-only key behind a symbol-less intersection", () => {
    // `graphic` distributes over `(GraphicComponentOption | ...) & { mainType?: 'graphic' }`,
    // producing per-branch intersections with neither a `.getSymbol()` nor an
    // alias symbol; `onclick` must still surface through the member decomposition.
    expect(result.keys).toContain("graphic.onclick")
  })

  it("holds only root-relative keys (no baseOption./options[]. self-recursion)", () => {
    // `baseOption` and `options` both embed another full `EChartsOption`; walking
    // into them would just re-derive every other key under those prefixes.
    expect(result.keys.some((key) => key.startsWith("baseOption") || key.startsWith("options"))).toBe(false)
  })

  it("is sorted and deduplicated", () => {
    const sorted = [...result.keys].sort()
    expect(result.keys).toEqual(sorted)
    expect(new Set(result.keys).size).toBe(result.keys.length)
  })

  it("records the installed echarts version", () => {
    expect(result.echarts).toMatch(/^\d+\.\d+\.\d+/)
  })
})

describe("formatOutput", () => {
  it("produces byte-stable output across two independent runs", () => {
    const first = formatOutput(generateKeys())
    const second = formatOutput(generateKeys())
    expect(first).toBe(second)
  }, 30000)

  it("ends with a single trailing newline", () => {
    const output = formatOutput(result)
    expect(output.endsWith("\n")).toBe(true)
    expect(output.endsWith("\n\n")).toBe(false)
  })
})
