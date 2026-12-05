import { afterEach, describe, expect, it, vi } from "vitest"
import {
  dayGroupLabel,
  formatBytes,
  compactTokens,
  formatClock,
  formatDuration,
  formatMb,
  formatMoney,
  formatNumber,
  formatRelative,
  formatRelativeDetailed,
  formatSeconds,
  relativeDateGroup,
} from "./format"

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

describe("formatRelativeDetailed", () => {
  const ago = (ms: number) => new Date(Date.now() - ms).toISOString()
  const MIN = 60 * 1000
  const HOUR = 60 * MIN
  const DAY = 24 * HOUR

  it("says just now under a minute", () => {
    expect(formatRelativeDetailed(ago(30 * 1000))).toBe("just now")
  })

  it("uses a single unit when the next one is zero", () => {
    expect(formatRelativeDetailed(ago(5 * MIN))).toBe("5 minutes ago")
    expect(formatRelativeDetailed(ago(1 * MIN))).toBe("1 minute ago")
  })

  it("combines the two largest units", () => {
    expect(formatRelativeDetailed(ago(HOUR + 12 * MIN))).toBe("1 hour, 12 minutes ago")
    expect(formatRelativeDetailed(ago(3 * DAY + 4 * HOUR))).toBe("3 days, 4 hours ago")
  })

  it("drops units smaller than the second largest", () => {
    expect(formatRelativeDetailed(ago(2 * DAY + 3 * HOUR + 45 * MIN))).toBe("2 days, 3 hours ago")
  })

  it("returns the input when it is not a date", () => {
    expect(formatRelativeDetailed("not-a-date")).toBe("not-a-date")
  })
})

describe("relativeDateGroup", () => {
  const ago = (ms: number) => new Date(Date.now() - ms).toISOString()
  const DAY = 24 * 60 * 60 * 1000

  it("buckets by calendar age", () => {
    vi.useFakeTimers()
    // Midday anchor so "yesterday" and "today" stay on their own calendar days.
    vi.setSystemTime(new Date("2026-01-10T12:00:00Z"))
    expect(relativeDateGroup(ago(0))).toBe("Today")
    expect(relativeDateGroup(ago(1 * DAY))).toBe("Yesterday")
    expect(relativeDateGroup(ago(4 * DAY))).toBe("Previous 7 days")
    expect(relativeDateGroup(ago(7 * DAY))).toBe("Previous 7 days")
    expect(relativeDateGroup(ago(8 * DAY))).toBe("Older")
    expect(relativeDateGroup(ago(30 * DAY))).toBe("Older")
    // A future timestamp (client clock behind the server) still reads as today.
    expect(relativeDateGroup(ago(-1 * DAY))).toBe("Today")
    vi.useRealTimers()
  })
})

describe("dayGroupLabel", () => {
  it("labels today and yesterday", () => {
    vi.useFakeTimers()
    // Midday anchor so yesterday and today stay on their own calendar days.
    vi.setSystemTime(new Date("2026-01-10T12:00:00Z"))
    expect(dayGroupLabel("2026-01-10T08:00:00Z")).toBe("Today")
    expect(dayGroupLabel("2026-01-09T08:00:00Z")).toBe("Yesterday")
    vi.useRealTimers()
  })

  it("shows the calendar day for a same-year date", () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date("2026-01-10T12:00:00Z"))
    expect(dayGroupLabel("2026-01-03T08:00:00Z")).toBe("Jan 3")
    vi.useRealTimers()
  })

  it("appends the year for a prior-year date", () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date("2026-01-10T12:00:00Z"))
    expect(dayGroupLabel("2025-12-31T08:00:00Z")).toBe("Dec 31, 2025")
    vi.useRealTimers()
  })

  it("treats a future timestamp as today", () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date("2026-01-10T12:00:00Z"))
    expect(dayGroupLabel("2026-01-11T08:00:00Z")).toBe("Today")
    vi.useRealTimers()
  })
})

describe("formatDuration", () => {
  const START = "2026-01-01T00:00:00Z"
  const at = (iso: string, s: number) => new Date(new Date(iso).getTime() + s * 1000).toISOString()

  it("shows seconds only under a minute", () => {
    expect(formatDuration(START, at(START, 32))).toBe("32s")
    expect(formatDuration(START, at(START, 0))).toBe("0s")
  })

  it("combines the two largest units", () => {
    expect(formatDuration(START, at(START, 4 * 60 + 32))).toBe("4m 32s")
    expect(formatDuration(START, at(START, 3600 + 12 * 60))).toBe("1h 12m")
    expect(formatDuration(START, at(START, 3 * 86400 + 2 * 3600))).toBe("3d 2h")
  })

  it("drops units below the second largest", () => {
    expect(formatDuration(START, at(START, 3600 + 12 * 60 + 45))).toBe("1h 12m")
  })

  it("measures against now when the end is omitted", () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(at(START, 90)))
    expect(formatDuration(START)).toBe("1m 30s")
    vi.useRealTimers()
  })

  it("clamps a negative span to zero", () => {
    expect(formatDuration(at(START, 10), START)).toBe("0s")
  })

  afterEach(() => {
    vi.useRealTimers()
  })
})

describe("formatClock", () => {
  const START = "2026-01-01T00:00:00Z"
  const at = (iso: string, s: number) => new Date(new Date(iso).getTime() + s * 1000).toISOString()

  it("renders sub-minute spans as 0:ss", () => {
    expect(formatClock(START, at(START, 7))).toBe("0:07")
    expect(formatClock(START, at(START, 47))).toBe("0:47")
  })

  it("renders minutes with zero-padded seconds", () => {
    expect(formatClock(START, at(START, 4 * 60 + 12))).toBe("4:12")
    expect(formatClock(START, at(START, 12 * 60 + 5))).toBe("12:05")
  })

  it("renders one hour and up as h:mm:ss", () => {
    expect(formatClock(START, at(START, 3600 + 3 * 60 + 9))).toBe("1:03:09")
    expect(formatClock(START, at(START, 3600))).toBe("1:00:00")
  })

  it("floors fractional seconds", () => {
    expect(formatClock(START, at(START, 47.9))).toBe("0:47")
  })

  it("measures against now when the end is omitted", () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(at(START, 90)))
    expect(formatClock(START)).toBe("1:30")
    vi.useRealTimers()
  })

  it("reads a naive-UTC start as UTC, not local time", () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date("2026-01-01T00:05:00Z"))
    // Server timestamps carry no offset; parsed as UTC this is a flat 5:00
    // regardless of the viewer's timezone.
    expect(formatClock("2026-01-01T00:00:00")).toBe("5:00")
    vi.useRealTimers()
  })

  it("returns the dash placeholder for an unparseable start", () => {
    expect(formatClock("not-a-date")).toBe("–")
  })

  afterEach(() => {
    vi.useRealTimers()
  })
})

describe("formatSeconds", () => {
  it("marks missing values", () => {
    expect(formatSeconds(null)).toBe("–")
    expect(formatSeconds(undefined)).toBe("–")
  })

  it("shows a whole zero without decimals", () => {
    expect(formatSeconds(0)).toBe("0s")
  })

  it("shows one decimal under 10 seconds", () => {
    expect(formatSeconds(1.2)).toBe("1.2s")
    expect(formatSeconds(9.96)).toBe("10.0s")
  })

  it("shows whole seconds at 10 and above", () => {
    expect(formatSeconds(10)).toBe("10s")
    expect(formatSeconds(32)).toBe("32s")
  })

  it("combines the two largest units", () => {
    expect(formatSeconds(4 * 60 + 32)).toBe("4m 32s")
    expect(formatSeconds(3600 + 12 * 60)).toBe("1h 12m")
  })

  it("clamps a negative value to zero", () => {
    expect(formatSeconds(-5)).toBe("0s")
  })
})

describe("formatMb", () => {
  it("marks missing values", () => {
    expect(formatMb(null)).toBe("–")
    expect(formatMb(undefined)).toBe("–")
  })

  it("delegates to formatBytes at the megabyte scale", () => {
    expect(formatMb(0)).toBe("0 B")
    expect(formatMb(1)).toBe("1.0 MB")
    expect(formatMb(1024)).toBe("1.0 GB")
  })
})

describe("formatMoney", () => {
  it("gives two decimals with the code after the number", () => {
    expect(formatMoney(12_345_678, "EUR")).toBe("12.35 EUR")
    expect(formatMoney(0, "EUR")).toBe("0.00 EUR")
  })

  it("signs negatives and rounds the magnitude", () => {
    expect(formatMoney(-3_200_000, "EUR")).toBe("-3.20 EUR")
    expect(formatMoney(1_004_999, "USD")).toBe("1.00 USD")
  })

  it("never renders a negative zero", () => {
    expect(formatMoney(-1, "EUR")).toBe("0.00 EUR")
  })

  it("groups thousands", () => {
    expect(formatMoney(1_234_000_000, "EUR")).toBe("1,234.00 EUR")
  })

  it("drops the space when the currency is unknown", () => {
    expect(formatMoney(1_000_000, "")).toBe("1.00")
  })
})

describe("compactTokens", () => {
  it("keeps small counts exact and floors thousands", () => {
    expect(compactTokens(999)).toBe("999")
    expect(compactTokens(175_983)).toBe("175k")
    expect(compactTokens(999_999)).toBe("999k")
  })

  it("switches to M with one decimal from a million", () => {
    expect(compactTokens(1_000_000)).toBe("1M")
    expect(compactTokens(5_100_000)).toBe("5.1M")
    expect(compactTokens(12_345_678)).toBe("12.3M")
  })
})
