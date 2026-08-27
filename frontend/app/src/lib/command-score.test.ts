/**
 * Characterizes the vendored command-score algorithm. The palette and
 * combobox rely on these matching behaviors, so a change to any of them is a
 * user-visible filtering regression.
 */
import { describe, expect, it } from "vitest"
import { commandScore } from "./command-score"

describe("commandScore", () => {
  it("scores an exact match 1", () => {
    expect(commandScore("theme", "theme", [])).toBe(1)
  })

  it("scores no match 0", () => {
    expect(commandScore("theme", "xyz", [])).toBe(0)
  })

  it("matches case-insensitively", () => {
    expect(commandScore("Theme: Dark", "theme", [])).toBeGreaterThan(0)
  })

  it("matches fuzzy abbreviations across words", () => {
    expect(commandScore("Open project", "opn prj", [])).toBeGreaterThan(0)
  })

  it("ranks a word-start match above a scattered match", () => {
    const wordStart = commandScore("Open project", "op", [])
    const scattered = commandScore("Copy password", "op", [])
    expect(wordStart).toBeGreaterThan(scattered)
  })

  it("ranks an exact match above a partial match", () => {
    const exact = commandScore("xfile", "xfile", [])
    const partial = commandScore("some xfile", "xfile", [])
    expect(exact).toBeGreaterThan(partial)
  })

  it("matches against aliases", () => {
    expect(commandScore("2", "eur", ["pypsa-eur"])).toBeGreaterThan(0)
    expect(commandScore("2", "zzz", ["pypsa-eur"])).toBe(0)
  })
})
