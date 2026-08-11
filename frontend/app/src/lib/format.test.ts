import { describe, expect, it } from "vitest"
import { formatBytes, formatNumber, formatRelative } from "./format"

describe("formatNumber", () => {
  it("marks missing values", () => {
    expect(formatNumber(null)).toBe("–")
    expect(formatNumber(undefined)).toBe("–")
    expect(formatNumber("")).toBe("–")
  })

  it("passes through unparsable strings", () => {
    expect(formatNumber("n/a")).toBe("n/a")
  })

  it("groups integers and drops the sign of zero", () => {
    expect(formatNumber(0)).toBe("0")
    expect(formatNumber(-0)).toBe("0")
    expect(formatNumber(1234567)).toBe("1,234,567")
  })

  it("goes exponential outside the readable range", () => {
    expect(formatNumber(1234567.89)).toBe("1.23e+6")
    expect(formatNumber(1e-9)).toBe("1.00e-9")
  })

  it("keeps whole numbers grouped up to a billion", () => {
    expect(formatNumber(1.5e6)).toBe("1,500,000")
    expect(formatNumber(2e9)).toBe("2.00e+9")
  })

  it("limits significant digits", () => {
    expect(formatNumber(3.14159265)).toBe("3.142")
    expect(formatNumber(3.14159265, 2)).toBe("3.1")
  })
})

describe("formatBytes", () => {
  it("marks missing values", () => {
    expect(formatBytes(null)).toBe("–")
    expect(formatBytes(undefined)).toBe("–")
    expect(formatBytes(Number.NaN)).toBe("–")
  })

  it("steps up rather than rendering a rounded-up unit", () => {
    // 1023.999… KB rounds to "1024.0" at one decimal, which is a megabyte.
    expect(formatBytes(1024 ** 2 - 1)).toBe("1.0 MB")
    expect(formatBytes(1024 ** 3 - 1)).toBe("1.0 GB")
  })

  it("keeps sub-kilobyte sizes in bytes", () => {
    expect(formatBytes(0)).toBe("0 B")
    expect(formatBytes(1023)).toBe("1023 B")
  })

  it("steps up one unit at a time", () => {
    expect(formatBytes(1024)).toBe("1.0 KB")
    expect(formatBytes(1024 ** 2)).toBe("1.0 MB")
    expect(formatBytes(1024 ** 4)).toBe("1.0 TB")
    // Beyond the last unit it keeps counting terabytes rather than inventing one.
    expect(formatBytes(1024 ** 5)).toBe("1024.0 TB")
  })
})

describe("formatRelative", () => {
  it("marks missing values", () => {
    expect(formatRelative(null)).toBe("–")
    expect(formatRelative("")).toBe("–")
  })

  it("returns the input when it is not a date", () => {
    expect(formatRelative("not-a-date")).toBe("not-a-date")
  })

  it("describes a past instant", () => {
    const past = new Date(Date.now() - 3 * 60 * 60 * 1000).toISOString()
    expect(formatRelative(past)).toBe("about 3 hours ago")
  })
})
