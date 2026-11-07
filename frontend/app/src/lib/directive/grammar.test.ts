import { describe, expect, it } from "vitest"
import {
  entityRefPattern,
  findContainer,
  formatEntityRef,
  formatLeafLine,
  parseEntityRef,
  parseLeafLine,
  trailingRefPattern,
} from "."

const KINDS = ["run", "network", "report"]

describe("leaf line", () => {
  it("accepts whitespace after the closing brace", () => {
    expect(parseLeafLine('::chart{title="x"}  \t')).toEqual({
      name: "chart",
      attrs: { title: "x" },
      raw: '::chart{title="x"}',
    })
  })

  it("accepts a bare name", () => {
    expect(parseLeafLine("::chart")?.attrs).toEqual({})
  })

  it("rejects a directive mid-line", () => {
    expect(parseLeafLine('text ::chart{title="x"}')).toBeNull()
  })

  it("rejects trailing text and further lines", () => {
    expect(parseLeafLine('::chart{a="1"} tail')).toBeNull()
    expect(parseLeafLine('::chart{a="1"}\nmore')).toBeNull()
  })

  it("formats and re-parses", () => {
    const attrs = { title: 'say "hi"', n: "a\nb" }
    expect(parseLeafLine(formatLeafLine("chart", attrs))?.attrs).toEqual(attrs)
    expect(formatLeafLine("chart", {})).toBe("::chart")
  })
})

describe("findContainer", () => {
  it("returns the inner text and raw", () => {
    expect(findContainer(":::row\n\na\n\n:::\nrest")).toEqual({
      name: "row",
      attrsText: undefined,
      raw: ":::row\n\na\n\n:::\n",
      inner: "\na\n",
    })
  })

  it("tracks nesting", () => {
    const found = findContainer(":::row\n:::row\nx\n:::\ny\n:::\nafter")
    expect(found?.inner).toBe(":::row\nx\n:::\ny")
  })

  it("ignores markers inside a fence", () => {
    const found = findContainer(":::row\n```\n:::\n```\n:::")
    expect(found?.inner).toBe("```\n:::\n```")
  })

  it("ignores a four-colon junk line", () => {
    expect(findContainer(":::row\n::::\n:::")?.inner).toBe("::::")
  })

  it("is null when unclosed or not a container", () => {
    expect(findContainer(":::row\nx")).toBeNull()
    expect(findContainer("text")).toBeNull()
  })

  it("keeps attrs text", () => {
    expect(findContainer(':::row{a="1"}\nx\n:::')?.attrsText).toBe('{a="1"}')
  })
})

describe("entity ref", () => {
  it("parses a ref at the start of the source", () => {
    expect(parseEntityRef('`:run{id="a"} tail', KINDS)).toBeNull()
    expect(parseEntityRef(':run{id="a"} tail', KINDS)).toEqual({
      kind: "run",
      id: "a",
      raw: ':run{id="a"}',
    })
  })

  it("rejects a missing or empty id and unknown kinds", () => {
    expect(parseEntityRef(":run{}", KINDS)).toBeNull()
    expect(parseEntityRef(':run{other="x"}', KINDS)).toBeNull()
    expect(parseEntityRef(':run{id=""}', KINDS)).toBeNull()
    expect(parseEntityRef(':task{id="x"}', KINDS)).toBeNull()
  })

  it("round trips an id with quotes, backslashes and braces", () => {
    const id = "a\"b\\c}d'e"
    const text = formatEntityRef("network", id)
    expect(parseEntityRef(text, KINDS)).toEqual({ kind: "network", id, raw: text })
  })

  it("finds refs with a global pattern", () => {
    const found = [...'x :run{id="a"} y :report{id=\'b"\'}'.matchAll(entityRefPattern(KINDS, "g"))]
    expect(found.map((m) => m[1])).toEqual(["run", "report"])
  })

  it("matches a trailing partial ref only", () => {
    const re = trailingRefPattern(KINDS)
    expect("see :network{id='a}b".replace(re, "")).toBe("see ")
    expect('see :run{id="a"} ok'.replace(re, "")).toBe('see :run{id="a"} ok')
  })
})
