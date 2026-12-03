/**
 * `ChatChart` in isolation: a `chart` part drawn through `ChartView` with no card, its title
 * above, a view-only `ChartPill` with Copy directive and Add to report. The compiling itself is
 * `ChartView`'s job.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { chartDirective } from "@/features/charts/attrs"
import { fixture, networkDefinition } from "@/features/charts/compilers/test-fixtures"
import type { ChartPart, ChartRenderResponse } from "@/lib/api/types"
import {
  EMPTY_CONTENTS,
  PROJECT,
  renderApp,
  routeProject,
  stubClipboard,
  stubFetch,
  toasts,
} from "@/test/query-harness"
import { useActiveSessions } from "./sessions"
import { ChatProjectContext } from "./chat-project"
import { ChatChart } from "./ChatChart"

const setOption = vi.fn()
const init = vi.fn(() => ({
  setOption,
  dispose: vi.fn(),
  resize: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getDom: vi.fn(),
}))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))

let restoreClipboard: (() => void) | undefined

afterEach(() => {
  vi.clearAllMocks()
  restoreClipboard?.()
  restoreClipboard = undefined
})

const PROJECT_ID = "44444444-4444-4444-8444-444444444444"
const PROJECT_RECORD = { ...PROJECT, id: PROJECT_ID }
const NET = "results/networks/base.record"
const DEFINITION: ChartPart["definition"] = networkDefinition("statistics.bar", [NET])
const DIRECTIVE = chartDirective(DEFINITION)

const PART: ChartPart = {
  type: "chart",
  project_id: PROJECT_ID,
  definition: DEFINITION,
  title: "Capacity by carrier",
}

const RENDERED: ChartRenderResponse = {
  ...fixture("statistics.bar"),
  definition: DEFINITION,
  directive: DIRECTIVE,
  networks: [{ id: NET, name: "Base case" }],
  title: "Capacity by carrier",
}

function mount(rendered: ChartRenderResponse = RENDERED, part: ChartPart = PART) {
  const http = stubFetch()
  http.route("/api/v1/charts/render", rendered)
  routeProject(http, PROJECT_RECORD)
  const view = renderApp(
    <ChatProjectContext.Provider value={PROJECT_ID}>
      <ChatChart part={part} />
    </ChatProjectContext.Provider>,
    { stub: http },
  )
  return { ...view, http }
}

vi.mock("@/features/map/MapDialog", () => ({ default: () => null }))

describe("ChatChart adjust action", () => {
  it("sends the chat format with the part's chart_id", async () => {
    useActiveSessions.setState({ pendingMessage: {} })
    mount(RENDERED, { ...PART, chart_id: "call_7" })
    await userEvent.click(await screen.findByRole("button", { name: "Adjust in chat" }))
    await userEvent.type(screen.getByLabelText("What to change"), "group by carrier{Enter}")
    expect(useActiveSessions.getState().pendingMessage[PROJECT_ID]).toBe(
      'Adjust the chat chart "Capacity by carrier" (chart call_7): group by carrier',
    )
  })

  it("shows no action for a part without chart_id", async () => {
    mount()
    await screen.findByRole("button", { name: "Fullscreen" })
    expect(screen.queryByRole("button", { name: "Adjust in chat" })).not.toBeInTheDocument()
  })
})

describe("ChatChart", () => {
  it("offers Open on map and Add to map for an input payload, neither for a statistics one", async () => {
    const grid = { ...fixture("grid.cells"), definition: DEFINITION }
    const { unmount } = mount(grid)
    expect(await screen.findByRole("button", { name: "Open on map" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Add to map" })).toBeInTheDocument()
    unmount()
    mount()
    await screen.findByRole("button", { name: "Fullscreen" })
    expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })

  it("renders the part's title and draws the chart with no card", async () => {
    const { container } = mount()

    expect(screen.getByText("Capacity by carrier")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(container.querySelector('[data-slot="card"]')).not.toBeInTheDocument()
  })

  it("posts the part's definition against the part's project", async () => {
    const { http } = mount()
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    expect(http.requests.find((r) => r.path === "/api/v1/charts/render")?.body).toEqual({
      project_id: PROJECT_ID,
      definition: DEFINITION,
    })
  })

  it("exposes Download PNG, CSV, Fullscreen and Copy directive, no Delete", async () => {
    mount()
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Download CSV" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Copy directive" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
    expect(await screen.findByRole("button", { name: "Add to report" })).toBeInTheDocument()
  })

  it("copies the part's directive and flips the label to Copied", async () => {
    const user = userEvent.setup()
    mount()
    const { writeText, restore } = stubClipboard()
    restoreClipboard = restore

    await user.click(screen.getByRole("button", { name: "Copy directive" }))

    expect(writeText).toHaveBeenCalledWith(DIRECTIVE)
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument()
  })

  it("posts the bare directive to the chosen report", async () => {
    const user = userEvent.setup()
    const REPORT_ID = "55555555-5555-4555-8555-555555555555"
    const { http } = mount()
    routeProject(http, PROJECT_RECORD, {
      contents: {
        ...EMPTY_CONTENTS,
        reports: [
          {
            id: REPORT_ID,
            name: "Overview",
            slug: "overview",
            network_paths: [],
            created_at: "2026-08-04T10:00:00Z",
            updated_at: "2026-08-04T10:00:00Z",
          },
        ],
      },
    })
    http.route(`/api/v1/reports/${REPORT_ID}/append`, {
      appended: true,
      report: {
        id: REPORT_ID,
        name: "Overview",
        slug: "overview",
        markdown: DIRECTIVE,
        created_at: "2026-08-04T10:00:00",
        updated_at: "2026-08-04T10:00:00",
        project_id: PROJECT_ID,
        effective_role: "owner",
      },
    })
    await user.click(await screen.findByRole("button", { name: "Add to report" }))
    await user.click(await screen.findByRole("menuitem", { name: "Overview" }))

    await waitFor(() =>
      expect(toasts()).toEqual([{ kind: "success", message: "Added to Overview", action: "Open" }]),
    )
    expect(http.requests.find((r) => r.path.endsWith("/append"))?.body).toEqual({
      markdown: DIRECTIVE,
    })
  })
})
