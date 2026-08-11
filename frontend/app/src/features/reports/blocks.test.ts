import { describe, expect, it } from "vitest"
import { insertBlock, insertSection, moveBlock, moveSection, type ReportContent } from "./blocks"

const block = (id: string) =>
  ({ type: "chart", id, title: id, statistic: "capex", viz: "bar", parameters: {}, width: 0.5 }) as const

const content = (): ReportContent => ({
  version: 2,
  sections: [
    { id: "s1", title: "One", blocks: [block("a"), block("b"), block("c")] },
    { id: "s2", title: "Two", blocks: [block("x")] },
  ],
})

const ids = (c: ReportContent, sectionId: string) =>
  c.sections?.find((s) => s.id === sectionId)?.blocks?.map((b) => b.id)

describe("moveBlock", () => {
  it("moves a block later in its own section, allowing for its own removal", () => {
    const out = moveBlock(content(), { sectionId: "s1", blockId: "a" }, { sectionId: "s1", index: 2 })
    expect(ids(out, "s1")).toEqual(["b", "a", "c"])
  })

  it("moves a block earlier in its own section", () => {
    const out = moveBlock(content(), { sectionId: "s1", blockId: "c" }, { sectionId: "s1", index: 0 })
    expect(ids(out, "s1")).toEqual(["c", "a", "b"])
  })

  it("moves a block to the end", () => {
    const out = moveBlock(content(), { sectionId: "s1", blockId: "a" }, { sectionId: "s1", index: 3 })
    expect(ids(out, "s1")).toEqual(["b", "c", "a"])
  })

  it("moves a block into another section at the asked-for slot", () => {
    const out = moveBlock(content(), { sectionId: "s1", blockId: "b" }, { sectionId: "s2", index: 0 })
    expect(ids(out, "s1")).toEqual(["a", "c"])
    expect(ids(out, "s2")).toEqual(["b", "x"])
  })

  it("leaves the document alone when the block is gone", () => {
    const before = content()
    expect(moveBlock(before, { sectionId: "s1", blockId: "zz" }, { sectionId: "s2", index: 0 })).toBe(before)
  })
})

describe("insertBlock", () => {
  it("lands right after the block it was asked for", () => {
    const out = insertBlock(content(), "s1", block("new"), "a")
    expect(ids(out, "s1")).toEqual(["a", "new", "b", "c"])
  })

  it("appends when no neighbour is named", () => {
    const out = insertBlock(content(), "s1", block("new"))
    expect(ids(out, "s1")).toEqual(["a", "b", "c", "new"])
  })

  it("appends when the neighbour is already gone", () => {
    const out = insertBlock(content(), "s1", block("new"), "zz")
    expect(ids(out, "s1")).toEqual(["a", "b", "c", "new"])
  })

  it("leaves the other sections alone", () => {
    const out = insertBlock(content(), "s1", block("new"), "a")
    expect(ids(out, "s2")).toEqual(["x"])
  })
})

describe("insertSection", () => {
  const fresh = { id: "s3", title: "Three", blocks: [] }

  it("lands right after the section it was asked for", () => {
    const out = insertSection(content(), fresh, "s1")
    expect(out.sections?.map((s) => s.id)).toEqual(["s1", "s3", "s2"])
  })

  it("appends when no neighbour is named or found", () => {
    expect(insertSection(content(), fresh).sections?.map((s) => s.id)).toEqual(["s1", "s2", "s3"])
    expect(insertSection(content(), fresh, "zz").sections?.map((s) => s.id)).toEqual(["s1", "s2", "s3"])
  })
})

describe("moveSection", () => {
  it("reorders sections", () => {
    const out = moveSection(content(), "s2", 0)
    expect(out.sections?.map((s) => s.id)).toEqual(["s2", "s1"])
  })

  it("dropping a section past itself accounts for its own removal", () => {
    const out = moveSection(content(), "s1", 2)
    expect(out.sections?.map((s) => s.id)).toEqual(["s2", "s1"])
  })

  it("leaves the document alone for an unknown section", () => {
    const before = content()
    expect(moveSection(before, "nope", 0)).toBe(before)
  })
})
