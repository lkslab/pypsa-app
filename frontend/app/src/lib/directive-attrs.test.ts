import { describe, expect, it } from "vitest"
import { formatAttrs, parseAttrs } from "./directive-attrs"

describe("parseAttrs", () => {
  it("parses quoted values", () => {
    expect(parseAttrs('kind="capacity" network="base"')).toEqual({ kind: "capacity", network: "base" })
  })

  it("parses unquoted tokens", () => {
    expect(parseAttrs("flag=raw")).toEqual({ flag: "raw" })
  })

  it("parses a mix of quoted and unquoted attrs", () => {
    expect(parseAttrs('kind="capacity" flag=raw')).toEqual({ kind: "capacity", flag: "raw" })
  })

  it("preserves insertion order", () => {
    expect(Object.keys(parseAttrs('b="2" a="1" c="3"'))).toEqual(["b", "a", "c"])
  })

  it("unescapes escaped quotes inside quoted values", () => {
    expect(parseAttrs('title="say \\"hi\\""')).toEqual({ title: 'say "hi"' })
  })

  it("unescapes escaped backslashes inside quoted values", () => {
    expect(parseAttrs('path="a\\\\b"')).toEqual({ path: "a\\b" })
  })

  it("handles values containing spaces when quoted", () => {
    expect(parseAttrs('title="a long title"')).toEqual({ title: "a long title" })
  })

  it("returns an empty record for empty input", () => {
    expect(parseAttrs("")).toEqual({})
  })

  it("returns an empty record for whitespace-only input", () => {
    expect(parseAttrs("   ")).toEqual({})
  })

  it("unescapes an escaped newline inside a quoted value", () => {
    expect(parseAttrs('title="line1\\nline2"')).toEqual({ title: "line1\nline2" })
  })

  it("leaves an unrecognized escape sequence untouched (backslash kept)", () => {
    expect(parseAttrs('title="a\\tb"')).toEqual({ title: "a\\tb" })
  })

  it("parses a single-quoted value with escapes", () => {
    expect(parseAttrs(`n='["a\\'b}"]' t='x\\\\y'`)).toEqual({ n: `["a'b}"]`, t: "x\\y" })
  })

  it("parses an empty quoted value", () => {
    expect(parseAttrs('title=""')).toEqual({ title: "" })
  })
})

describe("formatAttrs", () => {
  it("always quotes values", () => {
    expect(formatAttrs({ kind: "capacity", flag: "raw" })).toBe('kind="capacity" flag="raw"')
  })

  it("preserves insertion order", () => {
    expect(formatAttrs({ b: "2", a: "1", c: "3" })).toBe('b="2" a="1" c="3"')
  })

  it("single-quotes a value holding a double quote, escaping the single quote", () => {
    expect(formatAttrs({ title: 'say "hi"' })).toBe(`title='say "hi"'`)
    expect(formatAttrs({ n: `["a'b"]` })).toBe(`n='["a\\'b"]'`)
  })

  it("escapes backslashes in values", () => {
    expect(formatAttrs({ path: "a\\b" })).toBe('path="a\\\\b"')
  })

  it("serializes an empty value as empty quotes", () => {
    expect(formatAttrs({ title: "" })).toBe('title=""')
  })

  it("serializes an empty record as an empty string", () => {
    expect(formatAttrs({})).toBe("")
  })

  it("escapes a real newline as a backslash-n escape", () => {
    expect(formatAttrs({ title: "line1\nline2" })).toBe('title="line1\\nline2"')
  })
})

describe("parseAttrs/formatAttrs round trip", () => {
  it("round trips a representative attrs record", () => {
    const attrs = { kind: "capacity", title: 'say "hi"', path: "a\\b", empty: "" }
    expect(parseAttrs(formatAttrs(attrs))).toEqual(attrs)
  })
})
