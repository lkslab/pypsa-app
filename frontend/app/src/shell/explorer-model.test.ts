import { describe, expect, it } from "vitest"
import { NETWORK_ENTRY, RUN } from "@/test/query-harness"
import { useShellStore } from "./store"
import { buildExplorer, EXPLORER_KINDS, type ExplorerInput, type ExplorerRowModel } from "./explorer-model"

const net = (path: string, over: Record<string, unknown> = {}) => ({
  ...NETWORK_ENTRY,
  path,
  name: path.split("/").pop()!,
  origin: "upload",
  ...over,
})
const report = (id: string, network_paths: string[] = []) => ({ id, name: `Report ${id}`, network_paths })
const run = (id: string, status: string) => ({ ...RUN, id, status, configfile: `${id}.yaml` })

const input = (over: Partial<ExplorerInput> = {}): ExplorerInput => ({
  projectId: "A",
  lists: [],
  pins: {},
  foldedKinds: [],
  canEdit: true,
  open: () => {},
  activeKey: undefined,
  source: null,
  ...over,
})

const section = (model: ReturnType<typeof buildExplorer>, kind: string) => model.find((s) => s.kind === kind)!
const rowsOf = (model: ReturnType<typeof buildExplorer>, kind: string): ExplorerRowModel[] => {
  const body = section(model, kind).body
  if (body.state !== "rows") throw new Error(`body is ${body.state}`)
  return [...body.pinned, ...body.rows]
}

describe("buildExplorer", () => {
  it("orders sections Reports, Networks, Runs and omits an unavailable kind", () => {
    expect(EXPLORER_KINDS.map((k) => k.id)).toEqual(["report", "network", "run"])
    const lists = [
      { kind: "run", items: [], isError: false },
      { kind: "network", items: [], isError: false },
      { kind: "report", items: [], isError: false },
    ] as const
    expect(buildExplorer(input({ lists })).map((s) => s.kind)).toEqual(["report", "network", "run"])
    const off = lists.map((l) => (l.kind === "run" ? { ...l, unavailable: true } : l))
    expect(buildExplorer(input({ lists: off })).map((s) => s.kind)).toEqual(["report", "network"])
  })

  it("lists pins first in pin order and renders no pinned id missing from the list", () => {
    const before = useShellStore.getState().pins
    const model = buildExplorer(
      input({
        lists: [{ kind: "report", items: [report("a"), report("b"), report("c")], isError: false }],
        pins: { report: ["c", "gone", "a"] },
      }),
    )
    const body = section(model, "report").body
    if (body.state !== "rows") throw new Error("rows expected")
    expect(body.pinned.map((r) => r.ref.id)).toEqual(["c", "a"])
    expect(body.pinned.every((r) => r.pinned)).toBe(true)
    expect(body.rows.map((r) => r.ref.id)).toEqual(["b"])
    expect(useShellStore.getState().pins).toBe(before)
  })

  it("puts a folder heading on the first unpinned row of each folder only", () => {
    const model = buildExplorer(
      input({
        lists: [
          {
            kind: "network",
            items: [net("results/networks/a.nc"), net("results/networks/b.nc"), net("networks/c.nc")],
            isError: false,
          },
        ],
        pins: { network: ["results/networks/a.nc"] },
      }),
    )
    const rows = rowsOf(model, "network")
    expect(rows.map((r) => [r.ref.id, r.heading])).toEqual([
      ["results/networks/a.nc", undefined],
      ["results/networks/b.nc", "results/networks"],
      ["networks/c.nc", "networks"],
    ])
  })

  it("keeps the root folder group empty, and offers the note-row menu only when failed", () => {
    const model = buildExplorer(
      input({
        lists: [
          {
            kind: "network",
            items: [
              net("a.nc"),
              net("networks/b.nc", { state: "converting" }),
              net("networks/c.nc", { state: "failed", error: "boom" }),
            ],
            isError: false,
          },
        ],
        canEdit: true,
      }),
    )
    const rows = rowsOf(model, "network")
    const by = (id: string) => rows.find((r) => r.ref.id === id)!
    expect(by("a.nc").heading).toBe("")
    expect(by("networks/b.nc").menu).toEqual([])
    expect(by("networks/b.nc").title).toBe("networks/b.nc")
    expect(by("networks/c.nc").menu.length).toBeGreaterThan(0)
    expect(by("networks/c.nc").title).toBe("boom")
  })

  it("carries a converting note and badges it, and a failed newest row turns the badge failed", () => {
    const converting = buildExplorer(
      input({ lists: [{ kind: "network", items: [net("networks/a.nc", { state: "converting" })], isError: false }] }),
    )
    expect(rowsOf(converting, "network")[0]!.note).toBe("Converting…")
    expect(section(converting, "network").badge).toEqual({ active: 1, failed: false })

    const failed = buildExplorer(
      input({
        lists: [
          {
            kind: "network",
            items: [net("networks/a.nc", { state: "failed", error: "boom" }), net("networks/b.nc", { state: "converting" })],
            isError: false,
          },
        ],
      }),
    )
    expect(section(failed, "network").badge).toEqual({ active: 1, failed: true })
  })

  it("counts a live run as active and gives a clean history no badge", () => {
    const live = buildExplorer(
      input({ lists: [{ kind: "run", items: [run("r1", "RUNNING"), run("r2", "COMPLETED")], isError: false }] }),
    )
    expect(section(live, "run").badge).toEqual({ active: 1, failed: false })
    expect(section(live, "run").count).toBe(2)
    const clean = buildExplorer(input({ lists: [{ kind: "run", items: [run("r2", "COMPLETED")], isError: false }] }))
    expect(section(clean, "run").badge).toBeNull()
  })

  describe("links", () => {
    const lists = [
      { kind: "report", items: [report("r1", ["n/a.nc"]), report("r2", ["n/b.nc"])], isError: false },
      { kind: "network", items: [net("n/a.nc"), net("n/b.nc")], isError: false },
    ] as const
    const links = (source: ExplorerInput["source"]) => {
      const model = buildExplorer(input({ lists, source }))
      return Object.fromEntries(
        ["report", "network"].flatMap((k) => rowsOf(model, k).map((r) => [r.ref.id, r.link] as const)),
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
      input({ lists: [{ kind: "report", items: [report("a"), report("b")], isError: false }], activeKey: "report:b" }),
    )
    expect(rowsOf(model, "report").map((r) => r.active)).toEqual([false, true])
  })

  it("gives a viewer no row menu and no category actions", () => {
    const lists = [
      { kind: "report", items: [report("a")], isError: false },
      { kind: "network", items: [net("n/a.nc")], isError: false },
    ] as const
    const editor = buildExplorer(input({ lists }))
    expect(section(editor, "report").actions.length).toBeGreaterThan(0)
    expect(rowsOf(editor, "report")[0]!.menu.length).toBeGreaterThan(0)
    const viewer = buildExplorer(input({ lists, canEdit: false }))
    for (const s of viewer) expect(s.actions).toEqual([])
    expect(rowsOf(viewer, "report")[0]!.menu).toEqual([])
    expect(rowsOf(viewer, "network")[0]!.menu).toEqual([])
  })

  it("reports folds, an error body and an empty body", () => {
    const model = buildExplorer(
      input({
        foldedKinds: ["network"],
        lists: [
          { kind: "report", isError: true },
          { kind: "network", items: [], isError: false },
          { kind: "run", items: [], isError: false },
        ],
      }),
    )
    expect(section(model, "report").body).toEqual({ state: "error" })
    expect(section(model, "network").folded).toBe(true)
    expect(section(model, "network").body).toEqual({ state: "rows", pinned: [], rows: [] })
    expect(section(model, "run").body).toEqual({ state: "empty", message: "The assistant starts runs." })
  })
})
