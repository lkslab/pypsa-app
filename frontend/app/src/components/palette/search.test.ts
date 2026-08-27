/**
 * Covers the palette's filter-and-rank step. What matters is which commands
 * survive a query, in what order, and which groups disappear. cmdk used to
 * provide this behavior and the Base UI list now renders it verbatim.
 */
import { describe, expect, it } from "vitest"
import type { Command } from "./commands"
import { searchCommandGroups } from "./search"

const cmd = (id: string, label: string): Command => ({ id, label, group: "", run: () => {} })

const labels = (groups: ReturnType<typeof searchCommandGroups>) =>
  groups.map((g) => [g.value, g.items.map((c) => c.label)])

describe("searchCommandGroups", () => {
  const GROUPS: [string, Command[]][] = [
    ["Create", [cmd("c1", "Upload network"), cmd("c2", "New report")]],
    ["Theme", [cmd("t1", "Theme: Light"), cmd("t2", "Theme: Dark")]],
  ]

  it("returns all groups in declaration order for an empty query", () => {
    expect(labels(searchCommandGroups(GROUPS, ""))).toEqual([
      ["Create", ["Upload network", "New report"]],
      ["Theme", ["Theme: Light", "Theme: Dark"]],
    ])
  })

  it("drops non-matching commands and empty groups", () => {
    const groups: [string, Command[]][] = [
      ["G1", [cmd("1", "alpha"), cmd("2", "omega")]],
      ["G2", [cmd("3", "omega")]],
    ]
    // `omega` and the group names share no in-order `alp` letters, so they vanish.
    expect(labels(searchCommandGroups(groups, "alp"))).toEqual([["G1", ["alpha"]]])
  })

  it("matches on the group name as well as the label", () => {
    expect(labels(searchCommandGroups(GROUPS, "create"))).toEqual([
      ["Create", ["Upload network", "New report"]],
    ])
  })

  it("ranks better matches first within a group", () => {
    const groups: [string, Command[]][] = [
      ["G", [cmd("1", "beta alpha"), cmd("2", "alpha beta")]],
    ]
    // `alpha beta` matches `al` at the string start, `beta alpha` only at a word jump.
    expect(labels(searchCommandGroups(groups, "al"))).toEqual([["G", ["alpha beta", "beta alpha"]]])
  })

  it("ranks the group with the best match first", () => {
    const groups: [string, Command[]][] = [
      ["A", [cmd("1", "some xfile")]],
      ["B", [cmd("2", "xfile")]],
    ]
    expect(labels(searchCommandGroups(groups, "xfile"))).toEqual([
      ["B", ["xfile"]],
      ["A", ["some xfile"]],
    ])
  })
})
