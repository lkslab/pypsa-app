import { act, render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/client"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { useThemeStore } from "@/stores/theme"
import { stubFetch, testQueryClient } from "@/test/query-harness"
import { fixture, stringsIn } from "./compilers/test-fixtures"
import { ChartView } from "./ChartView"

const setOption = vi.fn()
const registerMap = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init, registerMap }))

afterEach(() => {
  vi.clearAllMocks()
  useThemeStore.setState({ isDark: false })
})

const PROJECT = "44444444-4444-4444-8444-444444444444"
const RENDERED: ChartRenderResponse = fixture("statistics.bar")
const DEFINITION = RENDERED.definition
const NET = DEFINITION.networks[0]
const GEO: ChartRenderResponse = fixture("capacity_map.capacity_map")
/** ECharts' built-in theme name, which no compiled option may carry. */
const BUILTIN_THEME = "dark"

type Applied = { series: { type: string }[]; textStyle: { color: string }; backgroundColor: string; geo?: { map: string } }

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

  it("posts the definition as the body and draws the compiled option, no theme name", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount()

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(init).toHaveBeenCalledWith(expect.any(HTMLDivElement))
    expect(init.mock.calls[0]).toHaveLength(1)
    const [applied] = setOption.mock.calls.at(-1) as [Applied]
    expect(applied.series[0].type).toBe("bar")
    expect(applied.backgroundColor).toBe("transparent")
    expect(applied.textStyle.color).toBe(chartTheme(false).ink)
    expect(stringsIn(applied)).not.toContain(BUILTIN_THEME)
    expect(http.requests.find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      method: "POST",
      body: { project_id: PROJECT, definition: DEFINITION },
    })
  })

  it("recompiles for the dark theme without refetching", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount()
    await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))

    act(() => useThemeStore.setState({ isDark: true }))

    await waitFor(() => expect(setOption).toHaveBeenCalledTimes(2))
    const [applied] = setOption.mock.calls.at(-1) as [Applied]
    expect(applied.textStyle.color).toBe(chartTheme(true).ink)
    expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(1)
  })

  it("registers the basemap once for a geo payload, then draws on it", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", GEO)

    render(
      <QueryClientProvider client={testQueryClient()}>
        <ChartView projectId={PROJECT} definition={GEO.definition} />
        <ChartView projectId={PROJECT} definition={GEO.definition} />
      </QueryClientProvider>,
    )

    await waitFor(() => expect(setOption).toHaveBeenCalledTimes(2))
    expect(registerMap).toHaveBeenCalledTimes(1)
    expect(registerMap).toHaveBeenCalledWith("europe_countries", expect.objectContaining({ type: "FeatureCollection" }))
    const [applied] = setOption.mock.calls.at(-1) as [Applied]
    expect(applied.geo?.map).toBe("europe_countries")
  })

  it("shows the compiler's refusal when the payload cannot be drawn", async () => {
    const http = stubFetch()
    const empty: ChartRenderResponse = {
      ...GEO,
      data: {
        ...GEO.data,
        kind: "geo",
        basemap: "europe_countries",
        pies: GEO.data.kind === "geo" ? GEO.data.pies.map((pie) => ({ ...pie, slices: pie.slices.map((s) => ({ ...s, value: 0 })) })) : [],
      },
    }
    http.route("/api/v1/charts/render", empty)

    mount(GEO.definition)

    expect(await screen.findByRole("alert")).toHaveTextContent("every bus has zero capacity; nothing to draw")
    expect(setOption).not.toHaveBeenCalled()
  })

  it("lists the payload's notes under the canvas", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { ...RENDERED, notes: ["2 empty series dropped"] })

    mount()

    expect(await screen.findByText("2 empty series dropped")).toBeInTheDocument()
  })
})
