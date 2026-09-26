/** The slash command table and its match against the composer text. */
import { describe, expect, it } from "vitest"
import { matchSlashCommands, SLASH_COMMANDS } from "./slash-commands"

describe("matchSlashCommands", () => {
  it("is null without a leading slash and empty on no match", () => {
    expect(matchSlashCommands("study")).toBeNull()
    expect(matchSlashCommands("/nope")).toEqual([])
  })

  it("lists every command on a bare slash and narrows by prefix", () => {
    expect(matchSlashCommands("/")).toEqual(SLASH_COMMANDS)
    expect(matchSlashCommands("/PLAY")?.map((c) => c.command)).toEqual(["playground"])
  })

  it("keeps only the commands whose target is visible", () => {
    const fresh = matchSlashCommands("/", ["study", "playground", null])
    expect(fresh?.map((c) => c.command)).toEqual(["study", "playground", "analyse"])

    const inStudy = matchSlashCommands("/", ["study"])
    expect(inStudy?.map((c) => c.command)).toEqual(["study"])

    const inPlayground = matchSlashCommands("/", ["study", null, "playground"])
    expect(inPlayground?.map((c) => c.command)).toEqual(["study", "playground", "analyse"])
  })

  it("maps /analyse to the main mode", () => {
    expect(SLASH_COMMANDS.find((c) => c.command === "analyse")?.target).toBeNull()
  })
})
