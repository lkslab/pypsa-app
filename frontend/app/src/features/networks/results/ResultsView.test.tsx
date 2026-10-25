/**
 * The Results section's states and actions: the board's figures, the error
 * and empty states, Send to project report and its sent state, Adjust as a
 * chat message, the focus scroll from a chat card, and the unseen badge clear.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { BoardEntry, ChartRenderResponse, LedgerRow } from "@/lib/api/client"
import { resetSeen } from "@/lib/api/queries"
import { useChatMessageIntent } from "@/features/assistant/chat-intents"
import { requestBoardFocus, useBoardFocus } from "@/stores/board-focus"
import { TabProvider } from "@/stores/tab-providers"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import { isUnseenKey, markUnseen, useUnseenStore } from "@/stores/unseen"
import { NETWORK_ENTRY, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { adjustMessage } from "@/features/boards"
import ResultsView from "./ResultsView"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn(), on: vi.fn(), off: vi.fn() }))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))
vi.mock("echarts/theme/dark", () => ({}))
vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const PROJECT_ID = "p1"
const PATH = "results/networks/base.record"
const KEY = `network:${PATH}`
const BOARD_PATH = `/api/v1/projects/${PROJECT_ID}/board`
const LEDGER_PATH = `/api/v1/projects/${PROJECT_ID}/ledger`

const DEFINITION: BoardEntry["definition"] = {
  source: "statistics",
  form: "bar",
  query: { metric: "installed_capacity" },
  networks: [PATH],
}

const RENDERED: ChartRenderResponse = {
  definition: DEFINITION,
  directive: "::chart{}",
  lint: { facet: null, notes: [], panels: 1, points: 1, series: null, series_count: 1, unit: null, x: null },
  networks: [{ id: PATH, name: "Base case" }],
  title: "Capacity by carrier",
  spec: { source: "statistics", form: "bar", height: 300, option: { series: [{ type: "bar", name: "Gas", data: [1] }] } },
}

const entry = (over: Partial<BoardEntry> = {}): BoardEntry => ({
  id: "e1",
  project_id: PROJECT_ID,
  scope_kind: "network",
  scope_id: PATH,
  position: 0,
  definition: DEFINITION,
  fingerprint: "f1",
  slug: "capacity_mix",
  title: "Capacity by carrier",
  gist: "Gas still leads the mix.",
  origin: "asked",
  message_id: null,
  version_drawn: "v1",
  sent_to_report_at: null,
  created_at: "2026-10-23T10:00:00Z",
  directive: "::chart{}",
  ...over,
})

const row = (slug: string, name: string, role: string, available = true, reason: string | null = null): LedgerRow => ({
  row_id: `${PATH}#${slug}`,
  scope: { kind: "network", id: PATH, name: "Base case" },
  network: { path: PATH, name: "Base case", run_id: null, origin: "workflow", solved: available, horizon: null },
  plot: { slug, number: 1, name, role, family: "results" },
  available,
  reason,
  definition: available ? DEFINITION : null,
  version: "v1",
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/charts/render", RENDERED)
  http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [{ ...NETWORK_ENTRY, path: PATH, name: "Base case" }] })
  useTabStore.setState({ projects: {}, activeProjectId: PROJECT_ID })
  useBoardFocus.setState({ target: null })
  useUnseenStore.setState({ keys: {}, baseline: {} })
  useChatMessageIntent.setState({ intent: null })
  resetSeen()
})

afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

function mount() {
  const tab: TabEntry = { key: KEY, desc: { kind: "network", path: PATH }, state: {} }
  const Wrapper = wrapper(testQueryClient())
  return render(
    <Wrapper>
      <TabProvider groupId="g1" entry={tab} isFocused>
        <ResultsView projectId={PROJECT_ID} path={PATH} />
      </TabProvider>
    </Wrapper>,
  )
}

const seenRequests = () => http.requests.filter((r) => r.method === "POST" && r.path.endsWith("/seen"))

describe("ResultsView", () => {
  it("lists the board's figures top first, with gist and origin, and draws each", async () => {
    http.route(BOARD_PATH, [
      entry({
        id: "e2",
        position: 1,
        title: "Energy balance",
        gist: "Wind carries the winter.",
        origin: "seeded",
        definition: { ...DEFINITION, query: { metric: "energy_balance" } },
      }),
      entry(),
    ])
    mount()

    const headings = await screen.findAllByRole("heading", { level: 2 })
    expect(headings.map((h) => h.textContent)).toEqual(["Capacity by carrier", "Energy balance"])
    expect(screen.getByText("Gas still leads the mix.")).toBeInTheDocument()
    expect(screen.getByText("Asked for in chat")).toBeInTheDocument()
    expect(screen.getByText("Picked at import")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(2)
    expect(document.querySelector('[data-slot="card"]')).not.toBeInTheDocument()
  })

  it("asks for the network's board by scope, the record path as a query parameter", async () => {
    http.route(BOARD_PATH, [entry()])
    mount()
    await screen.findByRole("heading", { level: 2 })
    const url = new URL(http.requests.find((r) => r.path === BOARD_PATH)!.url)
    expect(url.searchParams.get("kind")).toBe("network")
    expect(url.searchParams.get("id")).toBe(PATH)
  })

  it("shows an error with retry when the board cannot load", async () => {
    http.route(BOARD_PATH, { detail: "boom" }, 500)
    mount()
    expect(await screen.findByText(/Could not load/)).toBeInTheDocument()
    const before = http.requests.filter((r) => r.path === BOARD_PATH).length
    await userEvent.click(screen.getByRole("button", { name: "Try again" }))
    await waitFor(() => expect(http.requests.filter((r) => r.path === BOARD_PATH).length).toBe(before + 1))
  })

  it("lists what the catalogue can draw on an empty board, the rest behind a fold", async () => {
    http.route(BOARD_PATH, [])
    http.route(LEDGER_PATH, [
      row("capacity_mix", "Capacity mix", "Which carriers hold the capacity."),
      row("dispatch_weeks", "Dispatch weeks", "How the system runs in a typical week."),
      row("price_duration", "Price duration", "How often prices spike.", false, "The network has no price results."),
    ])
    mount()

    expect(await screen.findByText("No figures yet")).toBeInTheDocument()
    expect(screen.getByText("Capacity mix")).toBeInTheDocument()
    expect(screen.getByText("Which carriers hold the capacity.")).toBeInTheDocument()
    expect(screen.getByText("Dispatch weeks")).toBeInTheDocument()
    expect(screen.queryByText("Price duration")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Create|Add|New/ })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "1 not available" }))
    expect(await screen.findByText("Price duration")).toBeInTheDocument()
    expect(screen.getByText("The network has no price results.")).toBeInTheDocument()
  })

  it("says why when no plot applies to the network", async () => {
    http.route(BOARD_PATH, [])
    http.route(LEDGER_PATH, [
      row("capacity_mix", "Capacity mix", "Which carriers hold the capacity.", false, "The network is not solved."),
      row("dispatch_weeks", "Dispatch weeks", "How the system runs.", false, "The network is not solved."),
    ])
    mount()
    expect(await screen.findByText("No results to show")).toBeInTheDocument()
    expect(screen.getByText("The network is not solved.")).toBeInTheDocument()
    expect(screen.queryByText("No figures yet")).not.toBeInTheDocument()
  })

  it("sends a figure to the project report and tells the decision log", async () => {
    http.route(BOARD_PATH, [entry()])
    http.route(`/api/v1/projects/${PROJECT_ID}/boards/e1/report`, {
      report_id: "r1",
      sent_to_report_at: "2026-10-23T11:00:00Z",
    })
    mount()

    await userEvent.click(await screen.findByRole("button", { name: "Send to project report" }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === `/api/v1/projects/${PROJECT_ID}/boards/e1/report`)).toBe(true),
    )
    await waitFor(() => expect(seenRequests().map((r) => r.body)).toEqual([{ kind: "sent" }]))
  })

  it("marks a figure already in the project report and sends it no second time", async () => {
    http.route(BOARD_PATH, [entry({ sent_to_report_at: "2026-10-23T11:00:00Z" })])
    mount()

    const button = await screen.findByRole("button", { name: "Already in the project report" })
    expect(button).toHaveAttribute("aria-disabled", "true")
    expect(screen.getByText(/Sent to the project report/)).toBeInTheDocument()
    await userEvent.click(button)
    expect(http.requests.some((r) => r.path.endsWith("/report"))).toBe(false)
  })

  it("turns an adjustment into a chat message for the project", async () => {
    http.route(BOARD_PATH, [entry()])
    mount()

    await userEvent.click(await screen.findByRole("button", { name: "Adjust" }))
    const input = await screen.findByLabelText("Change this figure")
    await userEvent.type(input, "only the winter weeks")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    expect(useChatMessageIntent.getState().intent).toEqual({
      projectId: PROJECT_ID,
      message: adjustMessage("Capacity by carrier", "Base case", "e1", "only the winter weeks"),
    })
    await waitFor(() => expect(seenRequests().map((r) => r.body)).toEqual([{ kind: "adjusted" }]))
  })

  it("removes a figure through the pill's Delete", async () => {
    http.route(BOARD_PATH, [entry()])
    mount()
    await screen.findByRole("heading", { level: 2 })

    await userEvent.click(screen.getByRole("button", { name: "Delete" }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "DELETE" && r.path === `/api/v1/projects/${PROJECT_ID}/boards/e1`)).toBe(true),
    )
  })

  it("scrolls to the entry a chat card asked for, once, and rings it", async () => {
    const scrollIntoView = vi.fn()
    Element.prototype.scrollIntoView = scrollIntoView
    http.route(BOARD_PATH, [entry(), entry({ id: "e2", position: 1, title: "Energy balance" })])
    requestBoardFocus({ kind: "network", id: PATH }, "e2")
    mount()

    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    const section = document.getElementById("board-e2")!
    expect(within(section).getByRole("heading", { level: 2 })).toHaveTextContent("Energy balance")
    expect(section.className).toContain("ring-2")
    expect(useBoardFocus.getState().target).toBeNull()
  })

  it("refetches the board once for an entry it does not list yet, then lets the request go", async () => {
    Element.prototype.scrollIntoView = vi.fn()
    http.route(BOARD_PATH, [entry()])
    requestBoardFocus({ kind: "network", id: PATH }, "e9")
    mount()

    await waitFor(() => expect(http.requests.filter((r) => r.path === BOARD_PATH).length).toBe(2))
    await waitFor(() => expect(useBoardFocus.getState().target).toBeNull())
    expect(http.requests.filter((r) => r.path === BOARD_PATH).length).toBe(2)
  })

  it("clears the tab's unseen flag on mount", async () => {
    http.route(BOARD_PATH, [entry()])
    markUnseen(KEY)
    mount()
    await screen.findByRole("heading", { level: 2 })
    expect(isUnseenKey(KEY)).toBe(false)
  })

  it("tells the decision log the first time a figure is on screen", async () => {
    let callback: IntersectionObserverCallback | undefined
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(cb: IntersectionObserverCallback) {
          callback = cb
        }
        observe() {}
        disconnect() {}
      },
    )
    http.route(BOARD_PATH, [entry()])
    mount()
    await screen.findByRole("heading", { level: 2 })

    act(() => callback?.([{ isIntersecting: true } as IntersectionObserverEntry], {} as IntersectionObserver))
    await waitFor(() => expect(seenRequests().map((r) => r.body)).toEqual([{ kind: "viewed" }]))
  })
})
