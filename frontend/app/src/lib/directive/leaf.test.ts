/** `withCaption`: the caption attr set on a leaf line, the rest of the line untouched. */
import { describe, expect, it } from "vitest"
import { parseLeafLine, withCaption } from "./leaf"

const DIRECTIVE = `::chart{source="statistics" form="bar" networks='["a.record"]'}`

describe("withCaption", () => {
  it("throws for text that is not a leaf directive", () => {
    expect(() => withCaption("plain text", "Gist")).toThrow(/not a leaf directive/)
  })

  it("sets the caption and keeps the other attrs", () => {
    const out = parseLeafLine(withCaption(DIRECTIVE, "What is built"))
    expect(out?.name).toBe("chart")
    expect(out?.attrs).toEqual({
      ...parseLeafLine(DIRECTIVE)?.attrs,
      caption: "What is built",
    })
  })

  it("never writes a title", () => {
    expect(parseLeafLine(withCaption(DIRECTIVE, "Gist"))?.attrs).not.toHaveProperty("title")
  })

  it("replaces an existing caption", () => {
    const once = withCaption(DIRECTIVE, "One")
    expect(parseLeafLine(withCaption(once, "Two"))?.attrs.caption).toBe("Two")
  })

  it("returns the directive unchanged for a null caption", () => {
    expect(withCaption(DIRECTIVE, null)).toBe(DIRECTIVE)
  })
})
