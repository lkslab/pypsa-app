/**
 * groupedCommands decides what the palette offers. Its two guarantees — that a
 * command the context forbids never appears, and that groups come out in
 * declaration order — are stated only in a comment, and getting either wrong
 * shows the user an action the server will refuse.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { DEFAULT_FRAME, groupsOf, useTabStore } from "@/workspace"
import {
  commands,
  groupedCommands,
  entityCommands,
  projectCommands,
  sessionCommands,
  type CommandCtx,
} from "./commands"
import { EXPLORER_KINDS } from "./explorer-model"

const explorerKind = (id: string) => EXPLORER_KINDS.find((k) => k.id === id)!

const ids = (groups: [string, { id: string }[]][]) =>
  groups.flatMap(([, cs]) => cs.map((c) => c.id))
const navigate = () => {}
const toggleSidebar = () => {}
/** Every gate open, so a command missing from this list is one that is gated. */
const FULL: CommandCtx = {
  networkPath: "networks/n1.record",
  runsEnabled: true,
  canAdminister: true,
  inWorkspace: true,
  localFiles: true,
  navigate,
  toggleSidebar,
  selectSession: () => {},
  queryClient: testQueryClient(),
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

  it("offers no navigation to the withdrawn runs list, runs live in the explorer", () => {
    expect(commands.find((c) => c.id === "nav.runs")).toBeUndefined()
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
    expect(ids(groupedCommands({ ...FULL, localFiles: false }))).not.toContain("create.open")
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
    for (const id of ["editor.close", "editor.splitRight", "panel.chat"]) {
      expect(outside).not.toContain(id)
    }
  })

  it("offers the sidebar toggle off the workspace route too", () => {
    expect(ids(groupedCommands({ ...FULL, inWorkspace: false }))).toContain("panel.sidebar")
  })

  it("runs the host's toggleSidebar from the sidebar command", () => {
    const toggle = vi.fn()
    commands.find((c) => c.id === "panel.sidebar")!.run({ ...FULL, toggleSidebar: toggle })
    expect(toggle).toHaveBeenCalledOnce()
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
    useTabStore.getState().open({ kind: "network", path: "n1", projectId: "p1" })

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
    const dynamic = entityCommands(
      explorerKind("network"),
      [{ path: "n1", name: "Grid", state: "ready" }],
      "p1",
    )
    const all = ids(groupedCommands(FULL, dynamic))
    for (const cmd of dynamic) expect(all).toContain(cmd.id)
  })
})

/**
 * A report exists only inside a project, so the command is offered only where
 * there is one to create it into, and the project is part of the create itself.
 */
describe("create.report", () => {
  let fetchStub: FetchStub
  const create = commands.find((c) => c.id === "create.report")!
  const queryClient = testQueryClient()

  /** Run the command, returning the routes it navigated to. */
  const run = (ctx: Partial<CommandCtx> = {}) => {
    const routes: string[] = []
    create.run({
      navigate: (to) => routes.push(to),
      toggleSidebar,
      selectSession: () => {},
      queryClient,
      ...ctx,
    })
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
  beforeEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    useTabStore.getState().setActiveProject("p1")
  })
  afterEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })
  const openKeys = () => groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)

  it("labels a network by name and skips one that cannot open", () => {
    const built = entityCommands(
      explorerKind("network"),
      [
        { path: "a.record", name: "Grid", state: "ready" },
        { path: "b.nc", name: "Pending", state: "converting" },
        { path: "c.nc", name: "Broken", state: "failed" },
      ],
      "p1",
    )
    expect(built.map((c) => c.label)).toEqual(["Grid"])
    expect(built[0].group).toBe("Open network")
  })

  it("opens a network as a tab in the project without navigating", () => {
    const [cmd] = entityCommands(
      explorerKind("network"),
      [{ path: "n1", name: "Grid", state: "ready" }],
      "p1",
    )
    const routes: string[] = []
    cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(openKeys()).toEqual(["network:n1"])
    expect(routes).toEqual([])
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
      ...entityCommands(
        explorerKind("network"),
        [
          { path: "a", name: "A", state: "ready" },
          { path: "b", name: "B", state: "ready" },
        ],
        "p1",
      ),
      ...entityCommands(
        explorerKind("report"),
        [{ id: "r1", name: "R", network_paths: [], updated_at: "2026-01-01T00:00:00Z" }],
        "p1",
      ),
      ...entityCommands(explorerKind("run"), [{ id: "r1", workflow: "wf" }], "p1"),
      ...projectCommands([{ id: "p1", name: "P" }]),
    ]
    expect(new Set(built.map((c) => c.id)).size).toBe(built.length)
  })

  it("labels a run by runLabel: config basename, falling back to the repo name", () => {
    const [withConfig, withoutConfig] = entityCommands(
      explorerKind("run"),
      [
        { id: "r1", workflow: "https://github.com/org/wf.git", configfile: "config/test.yaml" },
        { id: "r2", workflow: "https://github.com/org/wf.git", configfile: null },
      ],
      "p1",
    )
    expect(withConfig?.label).toBe("test.yaml")
    expect(withoutConfig?.label).toBe("wf")
  })

  it("opens a report as a tab without navigating, grouped as Open report", () => {
    const [cmd] = entityCommands(
      explorerKind("report"),
      [{ id: "rp1", name: "Summary", network_paths: [], updated_at: "2026-01-01T00:00:00Z" }],
      "p1",
    )
    expect(cmd.id).toBe("report.rp1")
    expect(cmd.label).toBe("Summary")
    expect(cmd.group).toBe("Open report")
    expect(cmd.icon).toBe(explorerKind("report").Icon)
    const routes: string[] = []
    cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(openKeys()).toEqual(["report:rp1"])
    expect(routes).toEqual([])
  })

  it("opens a run as a tab without navigating", () => {
    const [cmd] = entityCommands(explorerKind("run"), [{ id: "r1", workflow: "wf" }], "p1")
    const routes: string[] = []
    cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(openKeys()).toEqual(["run:r1"])
    expect(routes).toEqual([])
  })
})

describe("sessionCommands", () => {
  afterEach(() => {
    useTabStore.setState({ frame: { ...DEFAULT_FRAME } })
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

  it("selects the session and shows the chat panel without navigating", () => {
    const [cmd] = sessionCommands([{ id: "s1", name: "First chat" }], "p1")
    useTabStore.setState({ frame: { ...DEFAULT_FRAME, chat: false } })
    const routes: string[] = []
    const selected: [string, string][] = []

    cmd.run({
      ...FULL,
      navigate: (to) => routes.push(to),
      selectSession: (p, s) => selected.push([p, s]),
    })

    expect(selected).toEqual([["p1", "s1"]])
    expect(useTabStore.getState().frame.chat).toBe(true)
    expect(routes).toEqual([])
  })
})
