import { afterEach, describe, expect, it } from "vitest"
import { NETWORK_ENTRY, RUN, testQueryClient } from "@/test/query-harness"
import { KINDS, type ExplorerGroupSpec, type ExplorerKind } from "@/workspace"
import type { NetworkEntry } from "@/lib/api/types"
import { useShellStore } from "./store"
import {
  buildExplorer,
  EXPLORER_KINDS,
  type ExplorerInput,
  type ExplorerRowModel,
} from "./explorer-model"

const net = (path: string, over: Record<string, unknown> = {}) => ({
  ...NETWORK_ENTRY,
  path,
  name: path.split("/").pop()!,
  origin: "upload",
  ...over,
})
const report = (id: string, network_paths: string[] = []) => ({
  id,
  name: `Report ${id}`,
  network_paths,
})
const run = (id: string, status: string) => ({ ...RUN, id, status, configfile: `${id}.yaml` })

const input = (over: Partial<ExplorerInput> = {}): ExplorerInput => ({
  projectId: "A",
  lists: [],
  pins: {},
  foldedKinds: [],
  foldedGroups: {},
  canEdit: true,
  open: () => {},
  queryClient: testQueryClient(),
  activeKey: undefined,
  source: null,
  unseen: {},
  ...over,
})

const section = (model: ReturnType<typeof buildExplorer>, kind: string) =>
  model.find((s) => s.kind === kind)!
const rowsOf = (model: ReturnType<typeof buildExplorer>, kind: string): ExplorerRowModel[] => {
  const body = section(model, kind).body
  if (body.state !== "rows") throw new Error(`body is ${body.state}`)
  return [...body.pinned, ...body.loose, ...body.groups.flatMap((g) => [...g.rows, ...g.more])]
}
const bodyOf = (model: ReturnType<typeof buildExplorer>, kind: string) => {
  const body = section(model, kind).body
  if (body.state !== "rows") throw new Error(`body is ${body.state}`)
  return body
}
const ids = (rows: ExplorerRowModel[]) => rows.map((r) => r.ref.id)

describe("buildExplorer", () => {
  it("orders sections Reports, Networks, Runs, Map and omits an unavailable kind", () => {
    expect(EXPLORER_KINDS.map((k) => k.id)).toEqual(["report", "network", "run", "map"])
    const lists = [
      { kind: "map", items: [] },
      { kind: "run", items: [] },
      { kind: "network", items: [] },
      { kind: "report", items: [] },
    ] as const
    expect(buildExplorer(input({ lists })).map((s) => s.kind)).toEqual([
      "report",
      "network",
      "run",
      "map",
    ])
    const off = lists.map((l) => (l.kind === "run" ? { ...l, unavailable: true } : l))
    expect(buildExplorer(input({ lists: off })).map((s) => s.kind)).toEqual([
      "report",
      "network",
      "map",
    ])
  })

  it("lists pins first in pin order and renders no pinned id missing from the list", () => {
    const before = useShellStore.getState().pins
    const model = buildExplorer(
      input({
        lists: [{ kind: "report", items: [report("a"), report("b"), report("c")] }],
        pins: { report: ["c", "gone", "a"] },
      }),
    )
    const body = section(model, "report").body
    if (body.state !== "rows") throw new Error("rows expected")
    expect(body.pinned.map((r) => r.ref.id)).toEqual(["c", "a"])
    expect(body.pinned.every((r) => r.pinned)).toBe(true)
    expect(ids(body.loose)).toEqual(["b"])
    expect(useShellStore.getState().pins).toBe(before)
  })

  it("keeps folder headings in order of first appearance for a kind without groupsOf", () => {
    const model = buildExplorer(
      input({
        lists: [
          {
            kind: "network",
            items: [
              net("results/networks/a.nc"),
              net("results/networks/b.nc"),
              net("networks/c.nc"),
              net("d.nc"),
            ],
          },
        ],
        pins: { network: ["results/networks/a.nc"] },
      }),
    )
    const body = bodyOf(model, "network")
    expect(ids(body.pinned)).toEqual(["results/networks/a.nc"])
    expect(body.loose).toEqual([])
    expect(body.groups.map((g) => [g.label, g.foldable, g.folded, ids(g.rows)])).toEqual([
      ["results/networks", false, false, ["results/networks/b.nc"]],
      ["networks", false, false, ["networks/c.nc"]],
      ["", false, false, ["d.nc"]],
    ])
  })

  it("offers the note-row menu only when failed", () => {
    const model = buildExplorer(
      input({
        lists: [
          {
            kind: "network",
            items: [
              net("networks/b.nc", { state: "converting" }),
              net("networks/c.nc", { state: "failed", error: "boom" }),
            ],
          },
        ],
        canEdit: true,
      }),
    )
    const rows = rowsOf(model, "network")
    const by = (id: string) => rows.find((r) => r.ref.id === id)!
    expect(by("networks/b.nc").menu).toEqual([])
    expect(by("networks/b.nc").title).toBe("networks/b.nc")
    expect(by("networks/c.nc").menu.length).toBeGreaterThan(0)
    expect(by("networks/c.nc").title).toBe("boom")
  })

  describe("foldable groups", () => {
    type Spec = ExplorerGroupSpec
    const spec = (id: string, over: Partial<Spec> = {}): Spec => ({
      id,
      label: `Run ${id}`,
      foldable: true,
      defaultFolded: false,
      ...over,
    })
    // Rows name their group through the network kind's `rowOf`, stubbed here.
    const explorer = KINDS.network.explorer as unknown as ExplorerKind<NetworkEntry, unknown>
    const rowOf = explorer.rowOf
    const groupsOfReal = explorer.groupsOf
    const withGroups = (
      specs: Spec[] | null,
      groupOf: (path: string) => { group?: string; minor?: boolean },
    ) => {
      explorer.groupsOf = () => specs
      explorer.rowOf = (n, projectId) => ({ ...rowOf(n, projectId), ...groupOf(n.path) })
    }
    afterEach(() => {
      explorer.rowOf = rowOf
      explorer.groupsOf = groupsOfReal
    })
    const items = ["x1", "y1", "x2", "loose", "x3"].map((p) => net(p))
    const lists = [{ kind: "network", items }] as const
    const groupOf = (path: string) => (path === "loose" ? { group: undefined } : { group: path[0] })

    it("renders pinned, loose, then groups in spec order keeping item order", () => {
      withGroups([spec("y", { defaultFolded: true }), spec("x")], groupOf)
      const body = bodyOf(buildExplorer(input({ lists, pins: { network: ["x2"] } })), "network")
      expect(ids(body.pinned)).toEqual(["x2"])
      expect(ids(body.loose)).toEqual(["loose"])
      expect(body.groups.map((g) => [g.key, g.id, g.label, ids(g.rows)])).toEqual([
        ["network:y", "y", "Run y", ["y1"]],
        ["network:x", "x", "Run x", ["x1", "x3"]],
      ])
    })

    it("takes the default fold unless foldedGroups overrides it", () => {
      withGroups([spec("y", { defaultFolded: true }), spec("x")], groupOf)
      const folds = (foldedGroups: Record<string, boolean>) =>
        bodyOf(buildExplorer(input({ lists, foldedGroups })), "network").groups.map((g) => g.folded)
      expect(folds({})).toEqual([true, false])
      expect(folds({ "network:y": false, "network:x": true })).toEqual([false, true])
    })

    it("folds minor rows under more only when a non-minor row is visible", () => {
      withGroups([spec("x"), spec("y")], (path) =>
        path === "loose"
          ? { group: undefined }
          : { group: path[0], minor: path === "x2" || path === "x3" || path === "y1" },
      )
      const body = bodyOf(buildExplorer(input({ lists })), "network")
      const [x, y] = body.groups
      expect([ids(x!.rows), ids(x!.more)]).toEqual([["x1"], ["x2", "x3"]])
      expect([ids(y!.rows), ids(y!.more)]).toEqual([["y1"], []])
    })

    it("drops groups without rows and carries the spec's header data", () => {
      withGroups([spec("none"), spec("x", { note: "n", attention: true }), spec("y")], groupOf)
      const body = bodyOf(buildExplorer(input({ lists })), "network")
      expect(body.groups.map((g) => g.id)).toEqual(["x", "y"])
      expect(body.groups[0]).toMatchObject({ note: "n", attention: true, menu: [] })
    })

    it("flags a row and its group header from the unseen labels", () => {
      withGroups([spec("x"), spec("y")], groupOf)
      const unseen = { "network:x2": ["New results"] }
      const body = bodyOf(buildExplorer(input({ lists, unseen })), "network")
      expect(body.groups.map((g) => [g.id, g.attention])).toEqual([
        ["x", true],
        ["y", false],
      ])
      expect(body.groups[0]!.rows.map((r) => r.unseen)).toEqual([[], ["New results"], []])
    })

    it("is loading while groupsOf returns null", () => {
      withGroups(null, groupOf)
      expect(section(buildExplorer(input({ lists })), "network").body).toEqual({
        state: "loading",
      })
    })

    it("puts a row of an unlisted group into a trailing non-foldable group", () => {
      withGroups([spec("x")], groupOf)
      const body = bodyOf(buildExplorer(input({ lists })), "network")
      expect(body.groups.map((g) => [g.id, g.label, g.foldable, g.folded, ids(g.rows)])).toEqual([
        ["x", "Run x", true, false, ["x1", "x2", "x3"]],
        ["y", "y", false, false, ["y1"]],
      ])
    })
  })

  it("carries a converting note and badges it, and a failed newest row turns the badge failed", () => {
    const converting = buildExplorer(
      input({
        lists: [{ kind: "network", items: [net("networks/a.nc", { state: "converting" })] }],
      }),
    )
    expect(rowsOf(converting, "network")[0]!.note).toBe("Converting…")
    expect(section(converting, "network").badge).toEqual({ active: 1, failed: false })

    const failed = buildExplorer(
      input({
        lists: [
          {
            kind: "network",
            items: [
              net("networks/a.nc", { state: "failed", error: "boom" }),
              net("networks/b.nc", { state: "converting" }),
            ],
          },
        ],
      }),
    )
    expect(section(failed, "network").badge).toEqual({ active: 1, failed: true })
  })

  it("counts a live run as active and gives a clean history no badge", () => {
    const live = buildExplorer(
      input({ lists: [{ kind: "run", items: [run("r1", "RUNNING"), run("r2", "COMPLETED")] }] }),
    )
    expect(section(live, "run").badge).toEqual({ active: 1, failed: false })
    expect(section(live, "run").count).toBe(2)
    const clean = buildExplorer(
      input({ lists: [{ kind: "run", items: [run("r2", "COMPLETED")] }] }),
    )
    expect(section(clean, "run").badge).toBeNull()
  })

  describe("links", () => {
    const lists = [
      { kind: "report", items: [report("r1", ["n/a.nc"]), report("r2", ["n/b.nc"])] },
      { kind: "network", items: [net("n/a.nc"), net("n/b.nc")] },
    ] as const
    const links = (source: ExplorerInput["source"]) => {
      const model = buildExplorer(input({ lists, source }))
      return Object.fromEntries(
        ["report", "network"].flatMap((k) =>
          rowsOf(model, k).map((r) => [r.ref.id, r.link] as const),
        ),
      )
    }

    it("fills the hovered row and its links and fades same-kind rows", () => {
      expect(links({ kind: "network", id: "n/a.nc", mode: "hover" })).toEqual({
        r1: "fill",
        r2: "fade",
        "n/a.nc": "fill",
        "n/b.nc": undefined,
      })
    })

    it("fills for a tab source without fading", () => {
      expect(links({ kind: "network", id: "n/a.nc", mode: "tab" })).toEqual({
        r1: "fill",
        r2: undefined,
        "n/a.nc": "fill",
        "n/b.nc": undefined,
      })
    })
  })

  it("marks the active row", () => {
    const model = buildExplorer(
      input({
        lists: [{ kind: "report", items: [report("a"), report("b")] }],
        activeKey: "report:b",
      }),
    )
    expect(rowsOf(model, "report").map((r) => r.active)).toEqual([false, true])
  })

  it("gives a viewer no row menu and no category actions", () => {
    const lists = [
      { kind: "report", items: [report("a")] },
      { kind: "network", items: [net("n/a.nc")] },
    ] as const
    const editor = buildExplorer(input({ lists }))
    expect(section(editor, "report").actions.length).toBeGreaterThan(0)
    expect(rowsOf(editor, "report")[0]!.menu.length).toBeGreaterThan(0)
    const viewer = buildExplorer(input({ lists, canEdit: false }))
    for (const s of viewer) expect(s.actions).toEqual([])
    expect(rowsOf(viewer, "report")[0]!.menu).toEqual([])
    expect(rowsOf(viewer, "network")[0]!.menu).toEqual([])
  })

  it("reports folds and an empty body", () => {
    const model = buildExplorer(
      input({
        foldedKinds: ["network"],
        lists: [
          { kind: "report", items: [report("a")] },
          { kind: "network", items: [] },
          { kind: "run", items: [] },
        ],
      }),
    )
    expect(section(model, "network").folded).toBe(true)
    expect(section(model, "network").body).toEqual({
      state: "rows",
      pinned: [],
      loose: [],
      groups: [],
    })
    expect(section(model, "run").body).toEqual({
      state: "empty",
      message: "The assistant starts runs.",
    })
  })

  describe("networks grouped by run", () => {
    const runsSource = (...rs: ReturnType<typeof run>[]) => ({
      enabled: true,
      pending: false,
      runs: rs,
    })
    const nets = [
      net("results/networks/a.nc", { run_id: "old" }),
      net("results/networks/b.nc", { run_id: "new" }),
      net("resources/networks/m.nc", { run_id: "new" }),
      net("results/networks/c.nc", { run_id: "gone-run-id-123" }),
      net("networks/loose.nc", { run_id: null }),
    ]
    const build = (
      over: Partial<ExplorerInput> = {},
      source: unknown = runsSource(run("new", "COMPLETED"), run("old", "COMPLETED")),
    ) =>
      buildExplorer(
        input({ lists: [{ kind: "network", items: nets, groupSource: source }], ...over }),
      )
    const view = (model: ReturnType<typeof buildExplorer>) =>
      bodyOf(model, "network").groups.map((g) => [g.label, g.folded, ids(g.rows), ids(g.more)])

    it("orders loose folders first, then runs newest first, unknown runs last, only the first open", () => {
      expect(view(build())).toEqual([
        ["networks", false, ["networks/loose.nc"], []],
        ["new.yaml", false, ["results/networks/b.nc"], ["resources/networks/m.nc"]],
        ["old.yaml", true, ["results/networks/a.nc"], []],
        ["Run gone-run", true, ["results/networks/c.nc"], []],
      ])
    })

    it("lists a pin first even when its run is folded", () => {
      const body = bodyOf(build({ pins: { network: ["results/networks/a.nc"] } }), "network")
      expect(ids(body.pinned)).toEqual(["results/networks/a.nc"])
      expect(body.groups.map((g) => g.label)).not.toContain("old.yaml")
    })

    it("is loading until the runs list arrives, and forms Run groups without Open run when runs are off", () => {
      expect(
        section(build({}, { enabled: true, pending: true, runs: undefined }), "network").body,
      ).toEqual({ state: "loading" })
      const groups = bodyOf(
        build({}, { enabled: false, pending: false, runs: undefined }),
        "network",
      ).groups
      expect(groups.map((g) => g.label)).toEqual(["networks", "Run old", "Run new", "Run gone-run"])
      expect(groups.flatMap((g) => g.menu)).toEqual([])
    })

    it("falls back to Run <id8> labels when the runs fetch failed instead of loading forever", () => {
      const groups = bodyOf(
        build({}, { enabled: true, pending: false, runs: undefined }),
        "network",
      ).groups
      expect(groups.map((g) => g.label)).toEqual(["networks", "Run old", "Run new", "Run gone-run"])
    })
  })
})
