import { describe, expect, it, beforeAll } from "vitest"

import { formatOutput, generateKeys } from "./echarts-function-keys.mjs"

describe("generateKeys", () => {
  /** @type {{ echarts: string, keys: string[] }} */
  let result

  beforeAll(() => {
    result = generateKeys()
  }, 30000)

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
    const output = formatOutput(generateKeys())
    expect(output.endsWith("\n")).toBe(true)
    expect(output.endsWith("\n\n")).toBe(false)
  })
})
