import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/client"
import { stubFetch, testQueryClient } from "@/test/query-harness"
import type { ChartDefinition } from "./definition"
import { ChartView } from "./ChartView"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn(), on: vi.fn(), off: vi.fn() }))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))
vi.mock("echarts/theme/dark", () => ({}))

afterEach(() => vi.clearAllMocks())

const PROJECT = "44444444-4444-4444-8444-444444444444"
const NET = "results/networks/base.record"

const DEFINITION: ChartDefinition = {
  source: "statistics",
  form: "bar",
  query: { metric: "installed_capacity" },
  networks: [NET],
}

const RENDERED: ChartRenderResponse = {
  definition: { source: "statistics", form: "bar", query: { metric: "installed_capacity" }, networks: [NET] },
  directive: "::chart{}",
  lint: { facet: null, notes: [], panels: 1, points: 1, series: null, series_count: 1, unit: null, x: null },
  networks: [{ id: NET, name: "Base case" }],
  title: "Capacity",
  spec: {
    source: "statistics",
    form: "bar",
    height: 300,
    option: { series: [{ type: "bar", name: "solar", colorKey: { dimension: "carrier", value: "solar" }, data: [1] }] },
  },
}

function mount(definition = DEFINITION) {
  return render(
    <QueryClientProvider client={testQueryClient()}>
      <ChartView projectId={PROJECT} definition={definition} />
    </QueryClientProvider>,
  )
}

describe("ChartView", () => {
  it("shows the server's detail on a 404, naming the path", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { detail: `${NET} is no record in this project` }, 404)

    mount()

    expect(await screen.findByRole("alert")).toHaveTextContent(`${NET} is no record in this project`)
    expect(setOption).not.toHaveBeenCalled()
  })

  it("shows the server's refusal detail on a 422", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { detail: "the frame has 3 dimensions; filter carrier to one" }, 422)

    mount()

    expect(await screen.findByRole("alert")).toHaveTextContent("the frame has 3 dimensions; filter carrier to one")
  })

  it("posts the inline definition and draws the bound option, coloured from the tokens", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount()

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls.at(-1) as [{ series: { itemStyle: { color: string } }[] }]
    expect(applied.series[0].itemStyle.color).toBe("#f9d002")
    expect(http.requests.find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      method: "POST",
      body: { project_id: PROJECT, source: "statistics", form: "bar", query: DEFINITION.query, networks: [NET] },
    })
  })

  it("sends the definition's facet in the render request", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount({ ...DEFINITION, facet: "network" })

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(http.requests.find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      body: { facet: "network" },
    })
  })

  it("lists the spec's notes under the canvas", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { ...RENDERED, spec: { ...RENDERED.spec, notes: ["2 empty series dropped"] } })

    mount()

    expect(await screen.findByText("2 empty series dropped")).toBeInTheDocument()
  })
})
