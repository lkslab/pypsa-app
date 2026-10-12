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
import type { ChartPart, ChartResponse } from "@/lib/api/client"
import { editorMarkdown, newReportEditor } from "@/features/reports/doc/editor"
import { registerReportEditor } from "@/features/reports/report-editors"
import { useTabStore } from "@/stores/tabs"
import { stubClipboard, stubFetch, testQueryClient } from "@/test/query-harness"
import { ChatChart } from "./ChatChart"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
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

const CHART_ID = "33333333-3333-4333-8333-333333333333"
const PROJECT_ID = "44444444-4444-4444-8444-444444444444"
const DIRECTIVE = `::chart{id="${CHART_ID.replaceAll("-", "")}"}`

const PART: ChartPart = {
  type: "chart",
  chart_id: CHART_ID,
  project_id: PROJECT_ID,
  title: "Capacity by carrier",
  directive: DIRECTIVE,
}

const CHART: ChartResponse = {
  id: CHART_ID,
  project_id: PROJECT_ID,
  recipe: "statistics",
  params: {},
  network_ids: [],
  meta: {},
  networks: [],
  spec: { recipe: "statistics", height: 300, option: { series: [{ type: "bar", name: "Gas", data: [1] }] } },
}

function mount() {
  const http = stubFetch()
  http.route(`/api/v1/charts/${CHART_ID}`, CHART)
  return render(
    <QueryClientProvider client={testQueryClient()}>
      <ChatChart part={PART} />
    </QueryClientProvider>,
  )
}

describe("ChatChart", () => {
  it("renders the part's title and draws the chart with no card", async () => {
    const { container } = mount()

    expect(screen.getByText("Capacity by carrier")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(container.querySelector('[data-slot="card"]')).not.toBeInTheDocument()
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

    expect(editorMarkdown(editor)).toBe(DIRECTIVE.replace('{id="', '{id="'))
    expect(toast.success).toHaveBeenCalledWith("Added to report")

    unregister()
    editor.destroy()
  })
})
