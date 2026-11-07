import { describe, expect, it, vi } from "vitest"
import { persisted } from "./persisted"

interface S {
  count: number
  label: string
  bump: () => void
}

describe("persisted", () => {
  const options = persisted<S, { count: number }>(
    "test-key",
    (raw) => ({
      count:
        typeof (raw as { count?: unknown })?.count === "number"
          ? (raw as { count: number }).count
          : 0,
    }),
    (s) => ({ count: s.count }),
  )
  const current: S = { count: 1, label: "live", bump: () => {} }

  it("merges the parsed payload over the current state", () => {
    expect(options.merge!({ count: 5, junk: true }, current)).toEqual({
      ...current,
      count: 5,
    })
  })

  it("hands the raw blob to parse", () => {
    const parse = vi.fn(() => ({ count: 2 }))
    const raw = { anything: [1] }
    persisted<S, { count: number }>("k", parse, (s) => ({ count: s.count })).merge!(raw, current)
    expect(parse).toHaveBeenCalledWith(raw)
  })

  it("carries the name and partialize and no version or migrate", () => {
    expect(options.name).toBe("test-key")
    expect(options.partialize!(current)).toEqual({ count: 1 })
    expect(options.version).toBeUndefined()
    expect(options.migrate).toBeUndefined()
  })
})
