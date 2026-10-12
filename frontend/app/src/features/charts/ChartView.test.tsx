import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ChartResponse } from "@/lib/api/client"
import { stubFetch, testQueryClient } from "@/test/query-harness"
import { ChartView } from "./ChartView"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))
vi.mock("echarts/theme/dark", () => ({}))

afterEach(() => vi.clearAllMocks())

const ID = "33333333-3333-4333-8333-333333333333"

const CHART: ChartResponse = {
  id: ID,
  project_id: "44444444-4444-4444-8444-444444444444",
  recipe: "statistics",
  params: {},
  network_ids: [],
  meta: { title: "Capacity" },
  networks: [],
  spec: {
    recipe: "statistics",
    height: 300,
    option: { series: [{ type: "bar", name: "solar", colorKey: { dimension: "carrier", value: "solar" }, data: [1] }] },
  },
}

function mount() {
  return render(
    <QueryClientProvider client={testQueryClient()}>
      <ChartView chartId={ID} />
    </QueryClientProvider>,
  )
}

describe("ChartView", () => {
  it("shows the server's refusal detail on a 422", async () => {
    const http = stubFetch()
    http.route(`/api/v1/charts/${ID}`, { detail: "the frame has 3 dimensions; filter carrier to one" }, 422)

    mount()

    expect(await screen.findByRole("alert")).toHaveTextContent("the frame has 3 dimensions; filter carrier to one")
    expect(setOption).not.toHaveBeenCalled()
  })

  it("draws the bound option, coloured from the tokens", async () => {
    const http = stubFetch()
    http.route(`/api/v1/charts/${ID}`, CHART)

    mount()

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls.at(-1) as [{ series: { itemStyle: { color: string } }[] }]
    expect(applied.series[0].itemStyle.color).toBe("#f9d002")
  })
})
