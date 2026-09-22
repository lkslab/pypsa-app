/**
 * `ChartPartCard` in isolation: it must mount `PlotChart`/`FigureChart` at
 * half width, read-only, and copy the part's own directive text. The
 * underlying components' own rendering contracts (frame defaults, error
 * slots) are `PlotChart.test.tsx`/`FigureChart.test.tsx`'s job; this file
 * only pins the card's own routing and the copy action.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { CustomFigurePart, NetworkResponse, PlotPart, PlotRenderResponse } from "@/lib/api/client"
import { PlotDataProvider } from "@/features/reports"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { ChartPartCard } from "./ChartPartCard"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

let restoreClipboard: (() => void) | undefined

function stubClipboard() {
  const writeText = vi.fn(() => Promise.resolve())
  const original = Object.getOwnPropertyDescriptor(navigator, "clipboard")
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true })
  restoreClipboard = () => {
    if (original) Object.defineProperty(navigator, "clipboard", original)
    else Reflect.deleteProperty(navigator, "clipboard")
  }
  return writeText
}

afterEach(() => {
  vi.clearAllMocks()
  restoreClipboard?.()
  restoreClipboard = undefined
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

const RENDER: PlotRenderResponse = {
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
        <ChartPartCard part={part} />
      </PlotDataProvider>
    </QueryClientProvider>,
  )
}

describe("ChartPartCard", () => {
  it("renders a plot part as a half-width PlotChart from the batch response", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })

    mount(PLOT_PART, http)

    expect(await screen.findByText("capacity default title")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
  })

  it("copies the plot part's directive to the clipboard", async () => {
    const http = stubFetch()
    http.route("/api/v1/plots/batch", { results: { "0": { ok: RENDER } } })
    const user = userEvent.setup()

    mount(PLOT_PART, http)
    await screen.findByText("capacity default title")
    // Stubbed only now: `userEvent.setup()` installs its own clipboard stub on
    // first use, which would otherwise clobber this one.
    const writeText = stubClipboard()
    await user.click(screen.getByRole("button", { name: "Copy directive" }))

    expect(writeText).toHaveBeenCalledWith("::plot{kind=capacity network=base}")
  })

  it("renders a custom-figure part as the project figure bundle", async () => {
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

  it("copies the custom-figure part's directive to the clipboard", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PROJECT_ID}/figures/fig1/figure.json`, {
      version: 1,
      option: { series: [] },
      datasets: {},
    })
    http.route(`/api/v1/projects/${PROJECT_ID}/figures/fig1/meta.json`, {
      title: "Meta title",
      networks: "custom",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })
    const user = userEvent.setup()

    mount(FIGURE_PART, http)
    await screen.findByText("Meta title")
    // Stubbed only now: `userEvent.setup()` installs its own clipboard stub on
    // first use, which would otherwise clobber this one.
    const writeText = stubClipboard()
    await user.click(screen.getByRole("button", { name: "Copy directive" }))

    expect(writeText).toHaveBeenCalledWith("::figure{id=fig1 project=demo}")
  })
})
