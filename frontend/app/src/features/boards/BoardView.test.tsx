/**
 * `BoardView` over the query harness: figures in board order with their origin lines, the empty
 * state, role gating of Remove and Restore, the two mutations on the wire, and the one-shot focus.
 */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { fixture, networkDefinition } from "@/features/charts/compilers/test-fixtures"
import type { Board, BoardFigure } from "@/lib/api/types"
import {
  PROJECT,
  apiRequests,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { useTabStore } from "@/workspace"
import { BoardView, boardScopeKey, requestBoardFocus } from "./index"

vi.mock("echarts", () => ({
  init: vi.fn(() => ({
    setOption: vi.fn(),
    dispose: vi.fn(),
    resize: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
    getDom: vi.fn(),
  })),
  registerMap: vi.fn(),
}))

const NET = "results/networks/base.record"
const SCOPE = boardScopeKey("network", NET)
const BOARD_PATH = "/api/v1/projects/p1/boards/network"

const figure = (over: Partial<BoardFigure>): BoardFigure => ({
  entry_id: "e1",
  slug: null,
  title: "Capacity",
  gist: "What is built",
  origin: "catalogue",
  definition: networkDefinition("statistics.bar", [NET]),
  ...over,
})

const board = (over: Partial<Board> = {}): Board => ({
  scope_kind: "network",
  scope_id: NET,
  name: "base",
  version: "v1",
  figures: [],
  hidden: [],
  skipped: [],
  ...over,
})

let http: FetchStub
const scrollIntoView = vi.fn()

function setup(role: "editor" | "viewer" = "editor") {
  http = stubFetch()
  routeProject(http, { ...PROJECT, effective_role: role })
  // The charts render route is not under test: a failing render shows inside the figure.
  http.route("/api/v1/charts/render", { detail: "no render in this test" }, 422)
  return http
}

const mount = () =>
  renderApp(<BoardView projectId="p1" kind="network" scopeId={NET} />, { stub: http })

beforeEach(() => {
  scrollIntoView.mockClear()
  Element.prototype.scrollIntoView = scrollIntoView
})

describe("BoardView", () => {
  it("renders figures in board order with their origin lines", async () => {
    setup()
    http.route(BOARD_PATH, {
      ...board({
        figures: [
          figure({ entry_id: "a", title: "First", origin: "catalogue" }),
          figure({ entry_id: "b", title: "Second", origin: "asked", gist: null }),
          figure({ entry_id: "c", title: "Third", origin: "adjusted" }),
        ],
      }),
    })
    mount()
    await screen.findByRole("heading", { name: "First" })
    const sections = document.querySelectorAll("section[id^='board-']")
    expect([...sections].map((s) => s.id)).toEqual(["board-a", "board-b", "board-c"])
    expect(screen.getByText("From the catalogue")).toBeInTheDocument()
    expect(screen.getByText("Asked for in chat")).toBeInTheDocument()
    expect(screen.getByText("Adjusted in chat")).toBeInTheDocument()
  })

  it("scrolls inside its pane, with figures and without", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "a", title: "First" })] }))
    const { unmount } = mount()
    const heading = await screen.findByRole("heading", { name: "First" })
    expect(heading.closest(".h-full.overflow-y-auto")).not.toBeNull()
    unmount()

    http.route(BOARD_PATH, board())
    mount()
    const empty = await screen.findByText("No figures yet")
    expect(empty.closest(".h-full.overflow-y-auto")).not.toBeNull()
  })

  it("lists the unsolved reason first in the empty state and links to the map", async () => {
    setup()
    const entry = { role: "r", title: "t", definition: null }
    http.route(
      BOARD_PATH,
      board({
        skipped: [
          { ...entry, slug: "a", skipped: "NO_LOAD" },
          { ...entry, slug: "b", skipped: "UNSOLVED" },
        ],
      }),
    )
    mount()
    const items = await screen.findAllByRole("listitem")
    expect(items[0]).toHaveTextContent(/not solved/i)
    expect(items[1]).toHaveTextContent(/load/i)
    const link = screen.getByRole("link", { name: /map/i })
    expect(link.getAttribute("href")).toContain("section=map")
  })

  it("shows a retry button on error that refetches", async () => {
    setup()
    http.route(BOARD_PATH, { detail: "boom" }, 500)
    mount()
    const retry = await screen.findByRole("button", { name: /retry/i })
    http.route(BOARD_PATH, board({ figures: [figure({ title: "Back" })] }))
    await userEvent.click(retry)
    expect(await screen.findByRole("heading", { name: "Back" })).toBeInTheDocument()
  })

  it("gives a viewer no Remove and no Restore", async () => {
    setup("viewer")
    http.route(
      BOARD_PATH,
      board({ figures: [figure({})], hidden: [{ slug: "gone", title: "Gone" }] }),
    )
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    expect(screen.getByText(/1 hidden figure/i)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^(delete|remove)/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /restore/i })).not.toBeInTheDocument()
  })

  it("shows Adjust to an editor and not to a viewer", async () => {
    for (const role of ["editor", "viewer"] as const) {
      setup(role)
      http.route(BOARD_PATH, board({ figures: [figure({})] }))
      const view = renderApp(
        <BoardView
          projectId="p1"
          kind="network"
          scopeId={NET}
          renderAdjust={() => <button>Adjust</button>}
        />,
        { stub: http },
      )
      await screen.findByRole("heading", { name: "Capacity" })
      expect(screen.queryByRole("button", { name: "Adjust" }) !== null).toBe(role === "editor")
      view.unmount()
    }
  })

  it("issues DELETE on Remove and POST on Restore", async () => {
    setup()
    http.route(
      BOARD_PATH,
      board({ figures: [figure({ entry_id: "e1" })], hidden: [{ slug: "gone", title: "Gone" }] }),
    )
    http.route(`${BOARD_PATH}/entries/e1`, board({ figures: [] }))
    http.route(`${BOARD_PATH}/restore`, board({ figures: [figure({ title: "Restored" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })

    await userEvent.click(screen.getByRole("button", { name: /restore/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Gone" }))
    expect(await screen.findByRole("heading", { name: "Restored" })).toBeInTheDocument()
    const restore = apiRequests(http).find((r) => r.path.endsWith("/restore"))
    expect(restore?.method).toBe("POST")
    expect(restore?.url).toContain("slug=gone")

    await userEvent.click(await screen.findByRole("button", { name: /^(delete|remove)/i }))
    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "DELETE")).toBe(true))
  })

  it("scrolls to a focused entry and rings it", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    act(() => requestBoardFocus(SCOPE, "e1"))
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    const el = document.getElementById("board-e1")!
    expect(el.className).toContain("ring-2")
  })

  it("refetches once when the focused entry is missing, then focuses it", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    http.route(
      BOARD_PATH,
      board({
        figures: [figure({ entry_id: "e1" }), figure({ entry_id: "e2", title: "New one" })],
      }),
    )
    const before = apiRequests(http).filter((r) => r.path === BOARD_PATH).length
    act(() => requestBoardFocus(SCOPE, "e2"))
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    expect(apiRequests(http).filter((r) => r.path === BOARD_PATH).length).toBe(before + 1)
    expect(document.getElementById("board-e2")).not.toBeNull()
  })

  it("refetches only once for an entry that never appears", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    const before = apiRequests(http).filter((r) => r.path === BOARD_PATH).length
    act(() => requestBoardFocus(SCOPE, "ghost"))
    await waitFor(() =>
      expect(apiRequests(http).filter((r) => r.path === BOARD_PATH).length).toBe(before + 1),
    )
    await new Promise((r) => setTimeout(r, 50))
    expect(apiRequests(http).filter((r) => r.path === BOARD_PATH).length).toBe(before + 1)
    expect(scrollIntoView).not.toHaveBeenCalled()
  })
})

describe("BoardView on a compare board", () => {
  it("says the run needs two members and lists the reasons", async () => {
    setup()
    http.route(
      "/api/v1/projects/p1/boards/compare",
      board({
        scope_kind: "compare",
        scope_id: "r1",
        skipped: [
          { role: "r", title: "t", definition: null, slug: "few-members", skipped: "FEW_MEMBERS" },
          { role: "r", title: "t", definition: null, slug: "stochastic", skipped: "STOCHASTIC" },
        ],
      }),
    )
    renderApp(<BoardView projectId="p1" kind="compare" scopeId="r1" />, { stub: http })
    expect(await screen.findByText("Needs two solved scenarios or horizons.")).toBeInTheDocument()
    expect(
      screen.getByText("The run has fewer than two solved scenarios or horizons."),
    ).toBeInTheDocument()
    expect(screen.getByText("A member is a stochastic network.")).toBeInTheDocument()
  })
})

describe("BoardView on a compare board without the few-members reason", () => {
  it("shows the reason, not the needs-two sentence", async () => {
    setup()
    http.route(
      "/api/v1/projects/p1/boards/compare",
      board({
        scope_kind: "compare",
        scope_id: "r1",
        skipped: [
          {
            role: "r",
            title: "t",
            definition: null,
            slug: "too-many-members",
            skipped: "TOO_MANY_MEMBERS",
          },
        ],
      }),
    )
    renderApp(<BoardView projectId="p1" kind="compare" scopeId="r1" />, { stub: http })
    expect(
      await screen.findByText("The run has more than twelve solved networks."),
    ).toBeInTheDocument()
    expect(screen.queryByText("Needs two solved scenarios or horizons.")).not.toBeInTheDocument()
  })
})

describe("BoardView on a run", () => {
  const RUN_BOARD_PATH = "/api/v1/projects/p1/boards/run"
  const RUN_ID = "11111111-1111-1111-1111-111111111111"
  const runBoard = (over: Partial<Board> = {}): Board =>
    board({ scope_kind: "run", scope_id: RUN_ID, name: "config.yaml", version: "r1", ...over })
  const mountRun = () =>
    renderApp(<BoardView projectId="p1" kind="run" scopeId={RUN_ID} />, { stub: http })

  it("reads the version from the response and never lists networks", async () => {
    setup()
    http.route(RUN_BOARD_PATH, runBoard({ figures: [figure({ title: "Lines" })] }))
    mountRun()
    await screen.findByRole("heading", { name: "Lines" })
    expect(apiRequests(http).some((r) => r.path.endsWith("/networks"))).toBe(false)
  })

  it("explains the empty state and shows the chat panel from its button", async () => {
    setup()
    http.route(RUN_BOARD_PATH, runBoard())
    useTabStore.setState((s) => ({ frame: { ...s.frame, chat: false } }))
    mountRun()
    expect(await screen.findByText(/ask the assistant for an input figure/i)).toBeInTheDocument()
    expect(screen.getByText(/as this run's config names them/i)).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: /map/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/not solved/i)).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /show chat/i }))
    expect(useTabStore.getState().frame.chat).toBe(true)
  })

  it("hides the show chat button while the chat is open", async () => {
    setup()
    http.route(RUN_BOARD_PATH, runBoard())
    useTabStore.setState((s) => ({ frame: { ...s.frame, chat: true } }))
    mountRun()
    expect(await screen.findByText(/ask the assistant for an input figure/i)).toBeInTheDocument()
    expect(screen.getByText(/as this run's config names them/i)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
  })

  it("renders the helper line above the figures", async () => {
    setup()
    http.route(RUN_BOARD_PATH, runBoard({ figures: [figure({ title: "Lines" })] }))
    mountRun()
    await screen.findByRole("heading", { name: "Lines" })
    expect(screen.getByText(/as this run's config names them/i)).toBeInTheDocument()
  })

  it("shows progress for a figure whose file is filling", async () => {
    setup()
    http.route(
      RUN_BOARD_PATH,
      runBoard({
        figures: [figure({ title: "Lines", definition: fixture("geometry.lines").definition })],
      }),
    )
    http.route(
      "/api/v1/charts/render",
      {
        detail: "filling",
        state: "filling",
        path: "inputs/lines.geojson",
        bytes_done: 1024,
        bytes_total: 4096,
      },
      409,
    )
    mountRun()
    expect(await screen.findByRole("status")).toHaveTextContent("Fetching inputs/lines.geojson")
    expect(screen.getByRole("progressbar")).toBeInTheDocument()
  })
})
