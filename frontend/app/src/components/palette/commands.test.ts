/**
 * groupedCommands decides what the palette offers. Its two guarantees — that a
 * command the context forbids never appears, and that groups come out in
 * declaration order — are stated only in a comment, and getting either wrong
 * shows the user an action the server will refuse.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, type FetchStub } from "@/test/query-harness"
import { groupsOf, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import {
  commands,
  groupedCommands,
  networkCommands,
  projectCommands,
  runCommands,
  sessionCommands,
  type CommandCtx,
} from "./commands"

const ids = (groups: [string, { id: string }[]][]) => groups.flatMap(([, cs]) => cs.map((c) => c.id))
const navigate = () => {}
/** Every gate open, so a command missing from this list is one that is gated. */
const FULL: CommandCtx = {
  networkId: "n1",
  runsEnabled: true,
  canAdminister: true,
  inWorkspace: true,
  isLocal: true,
  navigate,
}

describe("groupedCommands", () => {
  afterEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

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

  it("offers the write commands to a signed-in user", () => {
    expect(ids(groupedCommands(FULL))).toContain("create.network")
  })

  it("hides run navigation where runs are not enabled", () => {
    expect(ids(groupedCommands({ ...FULL, runsEnabled: false }))).not.toContain("nav.runs")
  })

  it("labels the runs navigation Runs", () => {
    expect(commands.find((c) => c.id === "nav.runs")?.label).toBe("Runs")
  })

  it("offers no manual run creation — the assistant starts runs", () => {
    expect(ids(groupedCommands(FULL))).not.toContain("create.run")
  })

  it("offers no navigation to the withdrawn reports, assistant and networks pages", () => {
    const all = ids(groupedCommands(FULL))
    expect(all).not.toContain("nav.reports")
    expect(all).not.toContain("nav.assistant")
    expect(all).not.toContain("nav.networks")
  })

  it("offers Import project only in local mode, where the register endpoint exists", () => {
    expect(ids(groupedCommands(FULL))).toContain("create.open")
    expect(ids(groupedCommands({ ...FULL, isLocal: false }))).not.toContain("create.open")
  })

  it("navigates to projects instead of a bare workspace", () => {
    const all = ids(groupedCommands(FULL))
    expect(all).toContain("nav.projects")
    expect(all).not.toContain("nav.workspace")
  })

  it("no longer offers a custom-folder project create in the palette", () => {
    expect(ids(groupedCommands(FULL))).not.toContain("create.project")
  })

  it("disables editor and view commands outside a project workspace", () => {
    const outside = ids(groupedCommands({ ...FULL, inWorkspace: false }))
    for (const id of ["editor.close", "editor.splitRight", "panel.sidebar", "panel.chat"]) {
      expect(outside).not.toContain(id)
    }
  })

  it("offers the sidebar toggle labeled for the expanding sidebar", () => {
    const sidebar = commands.find((c) => c.id === "panel.sidebar")
    expect(sidebar?.label).toBe("Toggle sidebar")
    expect(commands.find((c) => c.id === "panel.explorer")).toBeUndefined()
    expect(commands.some((c) => c.label === "Toggle explorer")).toBe(false)
  })

  it("offers no runs pane toggle", () => {
    expect(commands.find((c) => c.id === "panel.runs")).toBeUndefined()
  })

  it("names the panel toggles after the columns the frame has", () => {
    useTabStore.getState().setActiveProject("p1")
    useTabStore.getState().open({ kind: "network", networkId: "n1" })

    const all = ids(groupedCommands(FULL))
    expect(all).toContain("panel.sidebar")
    expect(all).toContain("panel.chat")
    expect(all).not.toContain("panel.outline")
    expect(all).not.toContain("panel.inspector")
  })

  it("hides the chat toggle in a workspace whose sole group has no entries", () => {
    useTabStore.getState().setActiveProject("p1")

    const all = ids(groupedCommands(FULL))
    expect(all).not.toContain("panel.chat")
    expect(all).toContain("panel.sidebar")
  })

  it("hides the chat toggle with no active project", () => {
    useTabStore.setState({ projects: {}, activeProjectId: null })

    const all = ids(groupedCommands(FULL))
    expect(all).not.toContain("panel.chat")
    expect(all).toContain("panel.sidebar")
  })

  it("appends dynamic commands into their group", () => {
    const dynamic = networkCommands([{ id: "n1", name: "Grid", filename: "grid.nc", project_id: "p1" }])
    const all = ids(groupedCommands(FULL, dynamic))
    for (const cmd of dynamic) expect(all).toContain(cmd.id)
  })
})

describe("nav.runs", () => {
  const nav = commands.find((c) => c.id === "nav.runs")!

  afterEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

  it("navigates to the active project's runs from inside a workspace", () => {
    useTabStore.getState().setActiveProject("p1")
    const routes: string[] = []
    nav.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(routes).toEqual(["/runs?project=p1"])
  })

  it("navigates to the unscoped runs list outside a workspace", () => {
    useTabStore.getState().setActiveProject("p1")
    const routes: string[] = []
    nav.run({ ...FULL, inWorkspace: false, navigate: (to) => routes.push(to) })
    expect(routes).toEqual(["/runs"])
  })

  it("navigates to the unscoped runs list inside a workspace with no active project", () => {
    const routes: string[] = []
    nav.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(routes).toEqual(["/runs"])
  })
})

/**
 * A report exists only inside a project, so the command is offered only where
 * there is one to create it into, and the project is part of the create itself.
 */
describe("create.report", () => {
  let fetchStub: FetchStub
  const create = commands.find((c) => c.id === "create.report")!

  /** Run the command, returning the routes it navigated to. */
  const run = (ctx: Partial<CommandCtx> = {}) => {
    const routes: string[] = []
    create.run({ navigate: (to) => routes.push(to), ...ctx })
    return routes
  }

  beforeEach(() => {
    fetchStub = stubFetch()
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

  afterEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    vi.unstubAllGlobals()
  })

  it("is offered only inside a project workspace", () => {
    expect(ids(groupedCommands(FULL))).toContain("create.report")
    expect(ids(groupedCommands({ ...FULL, inWorkspace: false }))).not.toContain("create.report")
  })

  it("names the active project in the create, then opens the report as a tab", async () => {
    useTabStore.getState().setActiveProject("p1")
    fetchStub.reply({ id: "r1", updated_at: "t1", project_id: "p1" })

    const routes = run({ inWorkspace: true })

    await vi.waitFor(() =>
      expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["report:r1"]),
    )
    expect(fetchStub.requests.map((r) => r.method)).toEqual(["POST"])
    expect(fetchStub.last()?.body).toMatchObject({ project_id: "p1" })
    expect(routes).toEqual([])
  })

  it("opens no tab when the create is refused", async () => {
    useTabStore.getState().setActiveProject("p1")
    fetchStub.reply({ detail: "nope" }, 403)

    const routes = run({ inWorkspace: true })

    await vi.waitFor(() => expect(fetchStub.requests).toHaveLength(1))
    expect(groupsOf(useTabStore.getState())[0].entries).toHaveLength(0)
    expect(routes).toEqual([])
  })
})

describe("dynamic command builders", () => {
  it("labels a network by name, falling back to its filename", () => {
    const [named, unnamed] = networkCommands([
      { id: "a", name: "Grid", filename: "grid.nc", project_id: "p1" },
      { id: "b", name: null, filename: "other.nc", project_id: "p1" },
    ])
    expect(named?.label).toContain("Grid")
    expect(unnamed?.label).toContain("other.nc")
  })

  it("navigates a network to its in-project path", () => {
    const [cmd] = networkCommands([{ id: "n1", name: "Grid", filename: "grid.nc", project_id: "p1" }])
    const routes: string[] = []
    cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(routes).toEqual(["/projects/p1/networks/n1"])
  })

  it("opens one project per entry at its workspace route", () => {
    const built = projectCommands([
      { id: "p1", name: "Alpha" },
      { id: "p2", name: "Beta" },
    ])
    expect(built.map((c) => c.label)).toEqual(["Alpha", "Beta"])
    const routes: string[] = []
    for (const cmd of built) cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(routes).toEqual(["/projects/p1", "/projects/p2"])
  })

  it("gives every command a distinct id so the palette can key on it", () => {
    const built = [
      ...networkCommands([
        { id: "a", name: "A", filename: "a.nc", project_id: "p1" },
        { id: "b", name: "B", filename: "b.nc", project_id: "p1" },
      ]),
      ...runCommands([{ id: "r1", workflow: "wf", project_id: "p1" }]),
      ...projectCommands([{ id: "p1", name: "P" }]),
    ]
    expect(new Set(built.map((c) => c.id)).size).toBe(built.length)
  })

  it("labels a run by its config basename, falling back to the repo name", () => {
    const [withConfig, withoutConfig] = runCommands([
      { id: "r1", workflow: "https://github.com/org/wf.git", configfile: "config/test.yaml", project_id: "p1" },
      { id: "r2", workflow: "https://github.com/org/wf.git", configfile: null, project_id: "p1" },
    ])
    expect(withConfig?.label).toBe("test.yaml")
    expect(withoutConfig?.label).toBe("wf")
  })

  it("navigates a run to its in-project run path", () => {
    const [cmd] = runCommands([{ id: "r1", workflow: "wf", project_id: "p1" }])
    const routes: string[] = []
    cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(routes).toEqual(["/projects/p1/runs/r1"])
  })
})

describe("sessionCommands", () => {
  afterEach(() => {
    useWorkspaceLayout.setState({ activeSessions: {}, chat: true })
  })

  it("labels a session by its name, grouped as Open chat", () => {
    const [cmd] = sessionCommands([{ id: "s1", name: "First chat" }], "p1")
    expect(cmd.label).toBe("First chat")
    expect(cmd.group).toBe("Open chat")
  })

  it("gives every session command a distinct id", () => {
    const built = sessionCommands(
      [
        { id: "s1", name: "First chat" },
        { id: "s2", name: "Second chat" },
      ],
      "p1",
    )
    expect(new Set(built.map((c) => c.id)).size).toBe(built.length)
    expect(built.map((c) => c.id)).toEqual(["chat.s1", "chat.s2"])
  })

  it("sets the active session and shows the chat panel without navigating from inside the project's workspace", () => {
    const [cmd] = sessionCommands([{ id: "s1", name: "First chat" }], "p1")
    useWorkspaceLayout.setState({ chat: false })
    const routes: string[] = []

    cmd.run({ ...FULL, navigate: (to) => routes.push(to), pathname: "/projects/p1/networks/n1" })

    expect(useWorkspaceLayout.getState().activeSessions).toEqual({ p1: "s1" })
    expect(useWorkspaceLayout.getState().chat).toBe(true)
    expect(routes).toEqual([])
  })

  it("navigates into the project when picked from another route", () => {
    const [cmd] = sessionCommands([{ id: "s1", name: "First chat" }], "p1")
    const routes: string[] = []

    cmd.run({ ...FULL, navigate: (to) => routes.push(to), pathname: "/runs" })

    expect(useWorkspaceLayout.getState().activeSessions).toEqual({ p1: "s1" })
    expect(routes).toEqual(["/projects/p1"])
  })
})
