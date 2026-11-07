import { describe, expect, it } from "vitest"
import { parseSkillCommand } from "./skills"

describe("parseSkillCommand", () => {
  it("parses a known skill and the text after it", () => {
    expect(parseSkillCommand("/study model Germany")).toEqual({
      skill: "study",
      rest: "model Germany",
    })
  })

  it("parses a bare skill with an empty rest", () => {
    expect(parseSkillCommand("/study")).toEqual({ skill: "study", rest: "" })
  })

  it("matches the name case-insensitively, as the menu does", () => {
    expect(parseSkillCommand("/Study plan it")).toEqual({ skill: "study", rest: "plan it" })
  })

  it("leaves an unknown skill as plain text", () => {
    expect(parseSkillCommand("/foo bar")).toBeNull()
  })

  it("only matches a leading command", () => {
    expect(parseSkillCommand("please /study this")).toBeNull()
  })

  it("requires whitespace or the end after the name", () => {
    expect(parseSkillCommand("/studyx")).toBeNull()
  })
})
