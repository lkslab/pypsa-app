/**
 * `ChatPlotChart` in isolation: no card, a view-only `ChartPill` with Copy
 * directive and Add to report standing in for the report's edit actions. The
 * underlying `PlotChart`/`FigureChart` rendering contracts (frame defaults,
 * error slots) are those components' own tests' job, this file only pins the
 * routing, the pill's action set, the copy behavior and the insert wiring.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { Editor } from "@tiptap/core"
import type { CustomFigurePart, NetworkResponse, PlotPart, PlotRender } from "@/lib/api/client"
import { PlotDataProvider } from "@/features/reports"
import { editorMarkdown, newReportEditor } from "@/features/reports/doc/editor"
import { registerReportEditor } from "@/features/reports/report-editors"
import { useTabStore } from "@/stores/tabs"
import { stubClipboard, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { ChatPlotChart } from "./ChatPlotChart"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

let restoreClipboard: (() => void) | undefined

const REPORT_PROJECT = "p1"
const REPORT_ID = "r1"

/** Seeds a focused report tab, the same shape `NewChatComposer.test.tsx` seeds. */
function focusReportTab(reportId: string) {
  const entry = { key: `report:${reportId}`, desc: { kind: "report" as const, reportId }, state: {} }
  useTabStore.setState({
    activeProjectId: REPORT_PROJECT,
    projects: {
      [REPORT_PROJECT]: { groups: [{ id: "g1", entries: [entry], activeKey: entry.key }], focusedGroupId: "g1" },
    },
  })
}

afterEach(() => {
  vi.clearAllMocks()
  restoreClipboard?.()
  restoreClipboard = undefined
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const NETWORK_ID = "11111111-1111-1111-1111-111111111111"
const PROJECT_ID = "22222222-2222-2222-2222-222222222222"

const NETWORK: NetworkResponse = {
  id: NETWORK_ID,
  filename: "base.nc",
  name: "Base case",
  created_at: "2026-01-01T00:00:00Z",
  project_id: "p1",
  effective_role: "editor",
  record_missing: false,
}

const RENDER: PlotRender = {
  kind: "capacity",
  network_id: NETWORK_ID,
  chart: "bar",
  params: {},
  option: { series: [{ type: "bar", name: "Gas", data: [1] }] },
  frame: { columns: ["a"], rows: [[1]] },
  frame_defaults: { title: "capacity default title", subtitle: null, unit: "MW" },
}

const PLOT_PART: PlotPart = {
  type: "plot",
  kind: "capacity",
  network_id: NETWORK_ID,
  params: {},
  directive: "::plot{kind=capacity network=base}",
}

const FIGURE_PART: CustomFigurePart = {
  type: "custom-figure",
  figure_id: "fig1",
  project_id: PROJECT_ID,
  title: "Custom bundle",
  directive: "::figure{id=fig1 project=demo}",
}

function mount(part: PlotPart | CustomFigurePart, http: FetchStub) {
  http.route(`/api/v1/networks/${NETWORK_ID}`, NETWORK)
  http.route(`/api/v1/networks/${NETWORK_ID}/components/Carrier`, {
    columns: [],
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 500,
    offset: 0,
    total: 0,
  })
  const qc = testQueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <PlotDataProvider>
        <ChatPlotChart part={part} />
      </PlotDataProvider>
    </QueryClientProvider>,
  )
}

describe("ChatPlotChart", () => {
  it("renders a plot part's frame title and canvas with no card", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })

    const { container } = mount(PLOT_PART, http)

    expect(await screen.findByText("capacity default title")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(container.querySelector('[data-slot="card"]')).not.toBeInTheDocument()
  })

  it("exposes Download PNG, Fullscreen and Copy directive, no Delete", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })

    mount(PLOT_PART, http)
    await screen.findByText("capacity default title")

    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Copy directive" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
  })

  it("pins the pill to its own title row instead of floating above it", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })

    mount(PLOT_PART, http)
    await screen.findByText("capacity default title")

    const pill = screen.getByRole("button", { name: "Download PNG" }).closest(".absolute")
    expect(pill).toHaveClass("top-0")
    expect(pill).not.toHaveClass("-top-9")
  })

  it("shows no Add to report button when no report tab is focused", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })

    mount(PLOT_PART, http)
    await screen.findByText("capacity default title")

    expect(screen.queryByRole("button", { name: "Add to report" })).not.toBeInTheDocument()
  })

  it("adds the directive to the focused report's editor and confirms with a toast", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })
    const user = userEvent.setup()

    const editor: Editor = newReportEditor({ content: "", editable: true })
    const unregister = registerReportEditor(REPORT_ID, "g1", editor)
    focusReportTab(REPORT_ID)

    mount(PLOT_PART, http)
    await screen.findByText("capacity default title")

    await user.click(await screen.findByRole("button", { name: "Add to report" }))

    expect(editorMarkdown(editor)).toBe('::plot{kind="capacity" network="base"}')
    expect(toast.success).toHaveBeenCalledWith("Added to report")

    unregister()
    editor.destroy()
  })

  it("copies the part's directive to the clipboard and flips the label to Copied", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })
    const user = userEvent.setup()

    mount(PLOT_PART, http)
    await screen.findByText("capacity default title")
    // Stubbed only now: `userEvent.setup()` installs its own clipboard stub on
    // first use, which would otherwise clobber this one.
    const { writeText, restore } = stubClipboard()
    restoreClipboard = restore
    await user.click(screen.getByRole("button", { name: "Copy directive" }))

    expect(writeText).toHaveBeenCalledWith("::plot{kind=capacity network=base}")
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument()
  })

  it("renders a custom-figure part through FigureChart", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PROJECT_ID}/figures/fig1/figure.json`, {
      version: 1,
      option: { series: [{ type: "bar", name: "Gas", data: [1, 2] }] },
      datasets: {},
    })
    http.route(`/api/v1/projects/${PROJECT_ID}/figures/fig1/meta.json`, {
      title: "Meta title",
      networks: "custom",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })

    mount(FIGURE_PART, http)

    expect(await screen.findByText("Meta title")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
  })
})
