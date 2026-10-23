/**
 * `ChatChart` in isolation: a `chart` part drawn through `ChartView` with no card, its title
 * above, a view-only `ChartPill` with Copy directive and Add to report. The binding itself is
 * `ChartView`'s and `bindFigure`'s own tests' job.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { Editor } from "@tiptap/core"
import type { ChartPart, ChartRenderResponse } from "@/lib/api/client"
import { editorMarkdown, newReportEditor } from "@/features/reports/doc/editor"
import { registerReportEditor } from "@/features/reports/report-editors"
import { useTabStore } from "@/stores/tabs"
import { stubClipboard, stubFetch, testQueryClient } from "@/test/query-harness"
import { ChatChart } from "./ChatChart"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn(), on: vi.fn(), off: vi.fn() }))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))
vi.mock("echarts/theme/dark", () => ({}))
vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

let restoreClipboard: (() => void) | undefined

afterEach(() => {
  vi.clearAllMocks()
  restoreClipboard?.()
  restoreClipboard = undefined
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const PROJECT_ID = "44444444-4444-4444-8444-444444444444"
const NET = "results/networks/base.record"
const DEFINITION: ChartPart["definition"] = {
  source: "statistics",
  form: "bar",
  query: { metric: "installed_capacity" },
  networks: [NET],
}
const DIRECTIVE = `::chart{source="statistics" form="bar" networks='["${NET}"]' query='{"metric":"installed_capacity"}'}`

const PART: ChartPart = {
  type: "chart",
  project_id: PROJECT_ID,
  definition: DEFINITION,
  title: "Capacity by carrier",
  directive: DIRECTIVE,
}

const RENDERED: ChartRenderResponse = {
  definition: DEFINITION,
  directive: DIRECTIVE,
  lint: { facet: null, notes: [], panels: 1, points: 1, series: null, series_count: 1, unit: null, x: null },
  networks: [{ id: NET, name: "Base case" }],
  title: "Capacity by carrier",
  spec: { source: "statistics", form: "bar", height: 300, option: { series: [{ type: "bar", name: "Gas", data: [1] }] } },
}

function mount() {
  const http = stubFetch()
  http.route("/api/v1/charts/render", RENDERED)
  const view = render(
    <QueryClientProvider client={testQueryClient()}>
      <ChatChart part={PART} />
    </QueryClientProvider>,
  )
  return { ...view, http }
}

describe("ChatChart", () => {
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
      source: "statistics",
      form: "bar",
      query: { metric: "installed_capacity" },
      networks: [NET],
      facet: null,
    })
  })

  it("exposes Download PNG, Fullscreen and Copy directive, no Delete", async () => {
    mount()
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Copy directive" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to report" })).not.toBeInTheDocument()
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

  it("adds the directive to the focused report's editor", async () => {
    const user = userEvent.setup()
    const editor: Editor = newReportEditor({ content: "", editable: true })
    const unregister = registerReportEditor("r1", "g1", editor)
    const entry = { key: "report:r1", desc: { kind: "report" as const, reportId: "r1" }, state: {} }
    useTabStore.setState({
      activeProjectId: "p1",
      projects: { p1: { groups: [{ id: "g1", entries: [entry], activeKey: entry.key }], focusedGroupId: "g1" } },
    })

    mount()
    await user.click(await screen.findByRole("button", { name: "Add to report" }))

    expect(editorMarkdown(editor)).toBe(DIRECTIVE)
    expect(toast.success).toHaveBeenCalledWith("Added to report")

    unregister()
    editor.destroy()
  })
})
