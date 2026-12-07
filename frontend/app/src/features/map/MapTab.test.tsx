/** The Map tab composed over a recording stand-in for the engine. */
import { isDeepStrictEqual } from "node:util"
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MapCanvasProps, ScenePick } from "@/components/map"
import type { Board, BoardFigure, ChartRenderResponse } from "@/lib/api/types"
import { PROJECT, RUN, LIST_META, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { TabProvider, useTabStore, type TabEntry } from "@/workspace"
import MapTab from "./MapTab"

const canvas = vi.hoisted(() => ({ props: null as MapCanvasProps | null }))

vi.mock("@/components/map", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/components/map")>()
  return {
    ...original,
    MapCanvas: (props: MapCanvasProps) => {
      canvas.props = props
      return <div data-testid="map-canvas">{props.children}</div>
    },
  }
})

const modules = import.meta.glob<ChartRenderResponse>("@/features/charts/gallery/fixtures/*.json", {
  eager: true,
  import: "default",
})
const fixture = (name: string): ChartRenderResponse => {
  const hit = Object.entries(modules).find(([file]) => file.endsWith(`/${name}.json`))
  if (!hit) throw new Error(`no fixture ${name}`)
  return hit[1]
}

const KEY = "map:p1"

const figure = (name: string, title: string): BoardFigure => ({
  entry_id: `e-${name}`,
  title,
  gist: null,
  origin: "asked",
  slug: null,
  definition: fixture(name).definition,
})

const board = (figures: BoardFigure[]): Board => ({
  figures,
  hidden: [],
  name: "Map",
  scope_id: "p1",
  scope_kind: "map",
  skipped: [],
  version: "v1",
})

const stored = () =>
  useTabStore.getState().projects.p1.groups[0].entries.find((e) => e.key === KEY)!

function Harness() {
  const entry = useTabStore((s) => s.projects.p1.groups[0].entries.find((e) => e.key === KEY)!)
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <MapTab />
    </TabProvider>
  )
}

let http: FetchStub

function setup(
  figures: BoardFigure[],
  opts: {
    role?: "viewer" | "editor"
    runs?: boolean
    filling?: boolean
    fail?: boolean
  } = {},
) {
  const entry: TabEntry = {
    key: KEY,
    desc: { kind: "map", projectId: "p1" },
    state: { fields: {}, scratch: {} },
  }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: {
        groups: [{ id: "g1", entries: [entry], activeKey: KEY }],
        focusedGroupId: "g1",
      },
    },
  })
  http.route("/api/v1/projects/p1", {
    ...PROJECT,
    effective_role: opts.role ?? "editor",
  })
  if (opts.fail) http.route("/api/v1/projects/p1/boards/map", { detail: "boom" }, 500)
  else http.route("/api/v1/projects/p1/boards/map", board(figures))
  http.route("/api/v1/runs/", {
    data: opts.runs ? [{ ...RUN, id: "r9" }] : [],
    meta: { ...LIST_META },
  })
  const render = (req: { body: unknown }) => {
    const def = (req.body as { definition: BoardFigure["definition"] }).definition
    const hit = figures.find((f) => isDeepStrictEqual(f.definition, def))
    return fixture(hit?.entry_id.slice(2) ?? "")
  }
  if (opts.filling) {
    http.route("/api/v1/charts/render", { detail: "x", state: "filling", path: "pts.csv" }, 409)
  } else http.route("/api/v1/charts/render", render)
  renderApp(<Harness />, { stub: http, auth: { version: { runs_enabled: true } } })
}

beforeEach(() => {
  canvas.props = null
  useTabStore.setState(useTabStore.getInitialState())
  http = stubFetch()
})

describe("MapTab", () => {
  it("names the action in the empty state and links the latest run", async () => {
    setup([], { runs: true })
    expect(await screen.findByText(/Add to map/)).toBeInTheDocument()
    expect(await screen.findByRole("link", { name: /Open the latest run/ })).toHaveAttribute(
      "href",
      expect.stringContaining("r9"),
    )
  })

  it("has no run button when the project has no run", async () => {
    setup([])
    await screen.findByText(/Add to map/)
    expect(screen.queryByRole("link", { name: /latest run/ })).not.toBeInTheDocument()
  })

  it("renders layers top-first with file chips", async () => {
    setup([figure("grid.cells", "Wind"), figure("geometry.points", "Plants")])
    const rows = await screen.findAllByRole("listitem")
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent("Plants")
    expect(rows[1]).toHaveTextContent("Wind")
    expect(rows[1]).toHaveTextContent("cells.nc")
    await waitFor(() => expect(canvas.props!.groups![0]!.scene.rasters).toHaveLength(1))
    expect(canvas.props!.interleaved).toBe(true)
    expect(canvas.props!.groups![0]!.pick).toBe("stack")
  })

  it("shows one hover block per layer where two overlap", async () => {
    setup([figure("grid.cells", "Wind"), figure("geometry.points", "Plants")])
    await waitFor(() => expect(canvas.props!.groups).toHaveLength(2))
    const picks = [
      { kind: "shape", id: "0", layer: "e-geometry.points" },
      { kind: "cell", id: "grid", layer: "e-grid.cells", column: 0, row: 0 },
    ] as ScenePick[]
    act(() => canvas.props!.onHover({ pick: picks[0]!, picks, x: 40, y: 30 }))
    const card = screen.getByTestId("map-hover")
    expect(card).toHaveTextContent("Plants")
    expect(card).toHaveTextContent("Wind")
  })

  it("writes off when the eye is pressed", async () => {
    setup([figure("grid.cells", "Wind")])
    await userEvent.click(await screen.findByRole("button", { name: "Hide Wind" }))
    expect(stored().state.fields.off).toBe("e-grid.cells")
    expect(await screen.findByRole("button", { name: "Show Wind" })).toBeInTheDocument()
  })

  it("shows no grip or remove to a viewer", async () => {
    setup([figure("grid.cells", "Wind")], { role: "viewer" })
    await screen.findByRole("button", { name: "Hide Wind" })
    expect(screen.queryByRole("button", { name: /Reorder/ })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Remove/ })).not.toBeInTheDocument()
  })

  it("shows the grip and remove to an editor", async () => {
    setup([figure("grid.cells", "Wind")])
    expect(await screen.findByRole("button", { name: "Reorder Wind" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Remove Wind" })).toBeInTheDocument()
  })

  it("shows a state row's text", async () => {
    setup([figure("geometry.points", "Plants")], { filling: true })
    const row = (await screen.findAllByRole("listitem"))[0]
    await waitFor(() => expect(within(row).getByText(/Fetching pts\.csv/)).toBeInTheDocument())
    expect(canvas.props!.groups).toHaveLength(0)
  })

  it("shows an error state, not the empty state, when the board fails to load", async () => {
    setup([], { fail: true })
    expect(await screen.findByText("The map could not be loaded")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
    expect(screen.queryByText(/Add to map/)).not.toBeInTheDocument()
  })

  it("keeps the panel open with a single opener on a wide container", async () => {
    setup([figure("grid.cells", "Wind")])
    await userEvent.click(await screen.findByRole("button", { name: "Close layers" }))
    expect(await screen.findAllByRole("button", { name: "Show layers" })).toHaveLength(1)
  })

  describe("narrow container", () => {
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth")
    beforeEach(() => {
      Object.defineProperty(HTMLElement.prototype, "clientWidth", {
        configurable: true,
        get: () => 500,
      })
    })
    afterEach(() => {
      if (original) Object.defineProperty(HTMLElement.prototype, "clientWidth", original)
      else delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth
    })

    it("collapses the panel to the Layers button and opens it as an overlay", async () => {
      setup([figure("grid.cells", "Wind")])
      const open = await screen.findByRole("button", { name: "Show layers" })
      expect(screen.queryByRole("button", { name: "Close layers" })).not.toBeInTheDocument()
      await userEvent.click(open)
      expect(await screen.findByRole("button", { name: "Close layers" })).toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Show layers" })).not.toBeInTheDocument()
    })
  })
})
