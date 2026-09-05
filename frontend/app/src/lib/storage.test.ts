/**
 * The one guarded path to localStorage. Every read and write is wrapped so a
 * private window, blocked site data, or corrupted content degrades to null /
 * a no-op instead of throwing into a render.
 */
import { afterEach, describe, expect, it, vi } from "vitest"
import { readJson, readString, writeJson, writeString } from "./storage"

const isNumberPair = (v: unknown): v is [number, number] =>
  Array.isArray(v) && v.length === 2 && v.every((n) => typeof n === "number")

afterEach(() => {
  vi.restoreAllMocks()
})

describe("readString / writeString", () => {
  it("round-trips a string", () => {
    writeString("k", "hello")
    expect(readString("k")).toBe("hello")
  })

  it("returns null for a key that was never set", () => {
    expect(readString("missing-key")).toBeNull()
  })

  it("returns null and does not throw when getItem throws", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    expect(readString("k")).toBeNull()
  })

  it("does not throw when setItem throws", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    expect(() => writeString("k", "v")).not.toThrow()
  })
})

describe("readJson / writeJson", () => {
  it("round-trips a validated JSON value", () => {
    writeJson("k", [1, 2])
    expect(readJson("k", isNumberPair)).toEqual([1, 2])
  })

  it("returns null for a key that was never set", () => {
    expect(readJson("missing-key", isNumberPair)).toBeNull()
  })

  it("returns null for corrupted JSON", () => {
    writeString("k", "{not json")
    expect(readJson("k", isNumberPair)).toBeNull()
  })

  it("returns null when the stored value fails validation", () => {
    writeJson("k", { wrong: "shape" })
    expect(readJson("k", isNumberPair)).toBeNull()
  })

  it("returns null and does not throw when getItem throws", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    expect(readJson("k", isNumberPair)).toBeNull()
  })

  it("does not throw when setItem throws", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    expect(() => writeJson("k", [1, 2])).not.toThrow()
  })
})
