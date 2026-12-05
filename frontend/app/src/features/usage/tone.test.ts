import { describe, expect, it } from "vitest"
import { BALANCE_TONE_CLASS, balanceTone } from "./tone"

describe("balanceTone", () => {
  it("is muted above 10% of the credit", () => {
    expect(balanceTone(50_000_000, 100_000_000)).toBe("muted")
  })

  it("is muted at exactly 10%", () => {
    expect(balanceTone(10_000_000, 100_000_000)).toBe("muted")
  })

  it("warns just below 10%", () => {
    expect(balanceTone(9_999_999, 100_000_000)).toBe("warning")
  })

  it("is destructive at zero and below", () => {
    expect(balanceTone(0, 100_000_000)).toBe("destructive")
    expect(balanceTone(-1, 100_000_000)).toBe("destructive")
  })

  it("changes tone only at zero without a credit", () => {
    expect(balanceTone(1, null)).toBe("muted")
    expect(balanceTone(0, null)).toBe("destructive")
  })

  it("maps tones to status classes", () => {
    expect(BALANCE_TONE_CLASS).toEqual({
      muted: "text-muted-foreground",
      warning: "text-warning",
      destructive: "text-destructive",
    })
  })
})
