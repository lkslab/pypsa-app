import { act, screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/types"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { useThemeStore } from "@/lib/theme"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { compileChart } from "./compilers"
import { chartStyle } from "./style"
import { fixture, networkDefinition, stringsIn } from "./compilers/test-fixtures"
import { ChartView } from "./ChartView"

const setOption = vi.fn()
const registerMap = vi.fn()
const init = vi.fn(() => ({
  setOption,
  dispose: vi.fn(),
  resize: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getDom: vi.fn(),
}))
vi.mock("echarts", () => ({ init, registerMap }))
const ensureBasemap = vi.hoisted(() => vi.fn((_id: string) => Promise.resolve()))
vi.mock("./basemaps", () => ({ ensureBasemap }))

afterEach(() => {
  vi.clearAllMocks()
  useThemeStore.setState({ isDark: false })
})

const PROJECT = "44444444-4444-4444-8444-444444444444"
const RENDERED: ChartRenderResponse = fixture("statistics.bar")
const DEFINITION = RENDERED.definition
const NET = networkDefinition("statistics.bar").networks[0]
const GEO: ChartRenderResponse = fixture("capacity_map.capacity_map")
const GEOMETRY: ChartRenderResponse = fixture("geometry.lines")
const FILE_PATH = "inputs/lines.geojson"
const doorBody = (state: string, extra: Record<string, unknown> = {}) => ({
  detail: state,
  state,
  path: FILE_PATH,
  ...extra,
})
/** ECharts' built-in theme name, which no compiled option may carry. */
const BUILTIN_THEME = "dark"

type Applied = {
  series: { type: string }[]
  textStyle: { color: string }
  backgroundColor: string
  geo?: { map: string }
}

function mount(stub: FetchStub, definition = DEFINITION) {
  return renderApp(<ChartView projectId={PROJECT} definition={definition} />, { stub })
}

describe("ChartView", () => {
  it("shows the server's detail on a 404, naming the path", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { detail: `${NET} is no record in this project` }, 404)

    mount(http)

    expect(await screen.findByRole("alert")).toHaveTextContent(
      `${NET} is no record in this project`,
    )
    expect(setOption).not.toHaveBeenCalled()
  })

  it.each([
    [409, "remote", `${FILE_PATH} is on the compute backend; ask the assistant to fetch it`],
    [409, "live", `A run is live; ${FILE_PATH} is not settled`],
    [413, "too_large", `${FILE_PATH} is too large to bring to the hub`],
    [404, "missing", `${FILE_PATH} not found`],
  ])("shows the %i %s state in the frame and asks once", async (status, state, text) => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", doorBody(state), status)

    mount(http, GEOMETRY.definition)

    expect(await screen.findByRole("status")).toHaveTextContent(text)
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("progressbar")).toBeNull()
    expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(1)
    expect(setOption).not.toHaveBeenCalled()
  })

  it("shows the server's refusal detail on a 422", async () => {
    const http = stubFetch()
    http.route(
      "/api/v1/charts/render",
      { detail: "the frame has 3 dimensions; filter carrier to one" },
      422,
    )

    mount(http)

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "the frame has 3 dimensions; filter carrier to one",
    )
  })

  it("posts the definition as the body and draws the compiled option, no theme name", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount(http)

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

    mount(http)
    await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))

    act(() => useThemeStore.setState({ isDark: true }))

    await waitFor(() => expect(setOption).toHaveBeenCalledTimes(2))
    const [applied] = setOption.mock.calls.at(-1) as [Applied]
    expect(applied.textStyle.color).toBe(chartTheme(true).ink)
    expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(1)
  })

  it("ensures the basemap a geo payload names before the chart draws on it", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", GEO)

    mount(http, GEO.definition)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const { basemap } = compileChart(GEO, {
      width: 900,
      isDark: false,
      style: chartStyle(GEO, false),
    })
    expect(basemap).toBe("europe_countries")
    expect(ensureBasemap).toHaveBeenCalledWith(basemap)
    expect(ensureBasemap.mock.invocationCallOrder[0]).toBeLessThan(init.mock.invocationCallOrder[0])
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
        pies:
          GEO.data.kind === "geo"
            ? GEO.data.pies.map((pie) => ({
                ...pie,
                slices: pie.slices.map((s) => ({ ...s, value: 0 })),
              }))
            : [],
      },
    }
    http.route("/api/v1/charts/render", empty)

    mount(http, GEO.definition)

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "every bus has zero capacity; nothing to draw",
    )
    expect(setOption).not.toHaveBeenCalled()
  })

  it("lists the payload's notes under the canvas", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { ...RENDERED, notes: ["2 empty series dropped"] })

    mount(http)

    expect(await screen.findByText("2 empty series dropped")).toBeInTheDocument()
  })

  it("re-queries while the file fills with its progress, then draws after a 200", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const http = stubFetch()
      http.route(
        "/api/v1/charts/render",
        doorBody("filling", { bytes_done: 1024, bytes_total: 4096 }),
        409,
      )

      mount(http, GEOMETRY.definition)

      expect(await screen.findByRole("status")).toHaveTextContent(
        `Fetching ${FILE_PATH} to the hub`,
      )
      expect(screen.getByRole("progressbar")).toBeInTheDocument()
      expect(setOption).not.toHaveBeenCalled()

      http.route("/api/v1/charts/render", GEOMETRY)
      await vi.advanceTimersByTimeAsync(3100)

      await vi.waitFor(() => expect(setOption).toHaveBeenCalled())
      expect(screen.queryByRole("status")).toBeNull()
      expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it("registers a geometry payload's map before the chart mounts", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", GEOMETRY)

    mount(http, GEOMETRY.definition)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const keys = registerMap.mock.calls.map(([key]) => key)
    expect(keys).toContain(GEOMETRY.data.kind === "geometry" ? GEOMETRY.data.key : "")
    expect(Math.max(...registerMap.mock.invocationCallOrder)).toBeLessThan(
      init.mock.invocationCallOrder[0],
    )
  })

  it("keeps a geometry chart mounted when the theme changes", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", GEOMETRY)

    mount(http, GEOMETRY.definition)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(init).toHaveBeenCalledTimes(1)
    setOption.mockClear()

    act(() => useThemeStore.setState({ isDark: true }))

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(init).toHaveBeenCalledTimes(1)
  })
})
