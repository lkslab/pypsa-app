/**
 * groupedCommands decides what the palette offers. Its two guarantees — that a
 * command the context forbids never appears, and that groups come out in
 * declaration order — are stated only in a comment, and getting either wrong
 * shows the user an action the server will refuse.
 */
import { describe, expect, it } from "vitest"
import { commands, groupedCommands, networkCommands, runCommands, type CommandCtx } from "./commands"

const ids = (groups: [string, { id: string }[]][]) => groups.flatMap(([, cs]) => cs.map((c) => c.id))
const navigate = () => {}
const FULL: CommandCtx = {
  networkId: "n1",
  runsEnabled: true,
  canAdminister: true,
  readOnly: false,
  inWorkspace: true,
  navigate,
}

describe("groupedCommands", () => {
  it("groups in declaration order, each group appearing once", () => {
    const names = groupedCommands(FULL).map(([name]) => name)
    expect(names).toEqual([...new Set(names)])

    const declared: string[] = []
    for (const c of commands) if (!declared.includes(c.group)) declared.push(c.group)
    expect(names).toEqual(declared.filter((g) => names.includes(g)))
  })

  it("keeps commands in declaration order inside their group", () => {
    const create = groupedCommands(FULL).find(([name]) => name === "Create")?.[1] ?? []
    expect(create.map((c) => c.id)).toEqual(
      commands.filter((c) => c.group === "Create").map((c) => c.id),
    )
  })

  it("offers no writes on a read-only deployment", () => {
    expect(ids(groupedCommands({ ...FULL, readOnly: true }))).not.toContain("create.network")
    expect(ids(groupedCommands(FULL))).toContain("create.network")
  })

  it("hides run commands where runs are not enabled", () => {
    expect(ids(groupedCommands({ ...FULL, runsEnabled: false }))).not.toContain("create.run")
  })

  it("hides the assistant nav command where the agent is not enabled", () => {
    expect(ids(groupedCommands({ ...FULL, agentEnabled: false }))).not.toContain("nav.assistant")
    expect(ids(groupedCommands({ ...FULL, agentEnabled: true }))).toContain("nav.assistant")
  })

  it("hides the workspace views unless a network tab is focused", () => {
    const withNetwork = ids(groupedCommands(FULL))
    const without = ids(groupedCommands({ ...FULL, networkId: undefined }))
    expect(withNetwork.length).toBeGreaterThan(without.length)
  })

  it("keeps an unconditional command under every context", () => {
    expect(ids(groupedCommands({ navigate }))).toContain("nav.networks")
  })

  it("appends dynamic commands into their group", () => {
    const dynamic = networkCommands([{ id: "n1", name: "Grid", filename: "grid.nc" }])
    const all = ids(groupedCommands(FULL, dynamic))
    for (const cmd of dynamic) expect(all).toContain(cmd.id)
  })
})

describe("dynamic command builders", () => {
  it("labels a network by name, falling back to its filename", () => {
    const [named, unnamed] = networkCommands([
      { id: "a", name: "Grid", filename: "grid.nc" },
      { id: "b", name: null, filename: "other.nc" },
    ])
    expect(named?.label).toContain("Grid")
    expect(unnamed?.label).toContain("other.nc")
  })

  it("gives every command a distinct id so the palette can key on it", () => {
    const built = [
      ...networkCommands([
        { id: "a", name: "A", filename: "a.nc" },
        { id: "b", name: "B", filename: "b.nc" },
      ]),
      ...runCommands([{ id: "r1", workflow: "wf" }]),
    ]
    expect(new Set(built.map((c) => c.id)).size).toBe(built.length)
  })
})
