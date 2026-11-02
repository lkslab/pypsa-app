/** The URL field codecs, `list()` being the one with room for mistakes. */
import { describe, expect, it } from "vitest"
import { list } from "./field-codecs"

describe("list", () => {
  const codec = list()

  it("round-trips members that contain the separator", () => {
    const members = ["Line:", "Link:H2, blue", "a%b"]
    const raw = codec.format(members)
    expect(raw.split(",")).toHaveLength(3)
    expect(codec.parse(raw)).toEqual(members)
  })

  it("keeps order, drops empties and duplicates", () => {
    expect(codec.format(["b", "", "a", "b"])).toBe("b,a")
    expect(codec.parse("b,,a,b")).toEqual(["b", "a"])
  })

  it("formats the empty list as an empty string and parses it back", () => {
    expect(codec.format([])).toBe("")
    expect(codec.parse("")).toEqual([])
  })

  it("rejects a member with a malformed escape instead of throwing", () => {
    expect(codec.parse("a,%E0")).toBeNull()
  })
})
