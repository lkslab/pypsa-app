/**
 * `FigureChart` in isolation, a plain render (no Tiptap editor around it), the
 * frame plus canvas `FigureNodeView` wraps. `FigureNodeView.test.tsx` covers the
 * same rendering behaviour mounted through a real node view. This file pins the
 * component's own meta-defaults and source-fallback contract, the one Task 10's
 * chat figure part also mounts against. echarts is mocked the same way
 * `EChart.test.tsx` does it, since jsdom cannot render a real chart.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { FigureSpec } from "@/components/chart"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { FigureChart } from "./FigureChart"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
const registerMap = vi.fn()
const getMap = vi.fn(() => undefined)
vi.mock("echarts", () => ({ init, registerMap, getMap }))
vi.mock("echarts/theme/dark", () => ({}))

let http: FetchStub

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
const FIGURE_ID = "fig1"
const NETWORK_PATH = "results/networks/base.record"

const SPEC: FigureSpec = {
  version: 1,
  option: {
    xAxis: { type: "category", data: ["a", "b"] },
    yAxis: { type: "value" },
    series: [{ type: "bar", name: "Gas", data: [1, 2] }],
  },
  datasets: {},
}

const META = {
  title: "Meta title",
  subtitle: null,
  caption: null,
  source: "Meta source",
  networks: "custom" as const,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}


function figureRoute() {
  return `/api/v1/projects/${PROJECT_ID}/figures/${FIGURE_ID}/figure.json`
}
function metaRoute() {
  return `/api/v1/projects/${PROJECT_ID}/figures/${FIGURE_ID}/meta.json`
}

beforeEach(() => {
  http = stubFetch()
  // FigureChart's network lookup fires for every mount regardless of whether
  // the bundle names one, so every test needs a standing listing route.
  http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [] })
})

afterEach(() => {
  vi.clearAllMocks()
})

function mount(overrides: Partial<Parameters<typeof FigureChart>[0]> = {}) {
  const qc = testQueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <FigureChart
        projectId={PROJECT_ID}
        figureId={FIGURE_ID}
        frame={{}}
        width="full"
        stacked={false}
        selected={false}
        editable={false}
        {...overrides}
      />
    </QueryClientProvider>,
  )
}

describe("FigureChart", () => {
  it("shows meta defaults when the directive carries no frame attrs", async () => {
    http.route(figureRoute(), SPEC, 200)
    http.route(
      metaRoute(),
      {
        title: "Meta title",
        subtitle: "Meta subtitle",
        caption: "Meta caption",
        source: "Meta source",
        networks: "custom",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )

    mount()

    expect(await screen.findByText("Meta title")).toBeInTheDocument()
    expect(screen.getByText("Meta subtitle")).toBeInTheDocument()
    expect(screen.getByText("Meta caption")).toBeInTheDocument()
    expect(screen.getByText("Source: Meta source")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalled())
  })

  it("registers a map figure's GeoJSON before its option names it", async () => {
    const region = {
      type: "FeatureCollection",
      features: [
        {
          type: "Feature",
          properties: { name: "North" },
          geometry: { type: "Polygon", coordinates: [[[0, 0], [1, 0], [1, 1], [0, 0]]] },
        },
      ],
    }
    http.route(
      figureRoute(),
      {
        version: 1,
        option: { geo: { map: "region" }, series: [{ type: "map", map: "region", geoIndex: 0, data: [] }] },
        datasets: {},
        maps: { region },
      },
      200,
    )
    http.route(metaRoute(), META, 200)

    mount()

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(registerMap).toHaveBeenCalledTimes(1)
    const [name, geojson] = registerMap.mock.calls[0] as unknown as [string, unknown]
    expect(geojson).toEqual(region)
    const applied = setOption.mock.calls.at(-1)?.[0] as { geo: { map: string } }
    expect(applied.geo.map).toBe(name)
  })

  it("draws at the bundle's own height when it declares one", async () => {
    http.route(figureRoute(), { ...SPEC, height: 960 }, 200)
    http.route(metaRoute(), META, 200)

    const { container } = mount({ width: "1/2" })

    await waitFor(() => expect(init).toHaveBeenCalled())
    const slot = container.querySelector('[style*="height"]') as HTMLElement
    expect(slot.style.height).toBe("960px")
  })

  it("falls back to the width class height for a bundle without one", async () => {
    http.route(figureRoute(), SPEC, 200)
    http.route(metaRoute(), META, 200)

    const { container } = mount({ width: "1/2" })

    await waitFor(() => expect(init).toHaveBeenCalled())
    const slot = container.querySelector('[style*="height"]') as HTMLElement
    expect(slot.style.height).toBe("340px")
  })

  it("lets a directive attr win over the meta default", async () => {
    http.route(figureRoute(), SPEC, 200)
    http.route(
      metaRoute(),
      {
        title: "Meta title",
        networks: "custom",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )

    mount({ frame: { title: "Directive title" } })

    expect(await screen.findByText("Directive title")).toBeInTheDocument()
    expect(screen.queryByText("Meta title")).not.toBeInTheDocument()
  })

  it("falls back the source line to the first network's name when meta names no source", async () => {
    http.route(figureRoute(), SPEC, 200)
    http.route(
      metaRoute(),
      {
        title: "Meta title",
        networks: [{ path: NETWORK_PATH, missing: false }],
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, {
      data: [{ path: NETWORK_PATH, name: "Base case", state: "ready", origin: "workflow" }],
    })
    http.route(`/api/v1/projects/${PROJECT_ID}/networks/components/Carrier`, {
      columns: [],
      component: "Carrier",
      data: [],
      dtypes: {},
      index: [],
      limit: 500,
      offset: 0,
      total: 0,
    })

    mount()

    expect(await screen.findByText("Source: Base case")).toBeInTheDocument()
  })

  it("falls all the way back to custom when meta names no source and no network", async () => {
    http.route(figureRoute(), SPEC, 200)
    http.route(
      metaRoute(),
      {
        title: "Meta title",
        networks: "custom",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )

    mount()

    expect(await screen.findByText("Source: custom")).toBeInTheDocument()
  })

  it("does not show custom for a network-backed bundle before the network resolves", async () => {
    http.route(figureRoute(), SPEC, 200)
    http.route(
      metaRoute(),
      {
        title: "Meta title",
        networks: [{ path: NETWORK_PATH, missing: false }],
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )
    // The network itself is never in the project's listing in this test (the
    // beforeEach route stays empty), the bundle still names one, so the
    // source line must stay blank rather than read the "custom" literal meant only for a
    // bundle that names no network at all.
    http.route(`/api/v1/projects/${PROJECT_ID}/networks/components/Carrier`, {
      columns: [],
      component: "Carrier",
      data: [],
      dtypes: {},
      index: [],
      limit: 500,
      offset: 0,
      total: 0,
    })

    mount()

    await waitFor(() => expect(init).toHaveBeenCalled())
    expect(screen.queryByText("Source: custom", { exact: false })).not.toBeInTheDocument()
    expect(screen.queryByText(/^Source:/)).not.toBeInTheDocument()
  })

  it("labels the source network missing when the bundle cites a record that is gone", async () => {
    http.route(figureRoute(), SPEC, 200)
    http.route(
      metaRoute(),
      {
        title: "Meta title",
        networks: [{ path: NETWORK_PATH, missing: true }],
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )

    mount()

    expect(await screen.findByText("Source: network missing")).toBeInTheDocument()
  })

  it("shows the load-failed slot when meta.json fails with a non-404 error, even though figure.json itself loaded fine", async () => {
    http.route(figureRoute(), SPEC, 200)
    http.route(metaRoute(), { detail: "boom" }, 500)

    mount()

    // The meta query retries once with backoff (same rule `useProjectFigure` uses), so the figure
    // itself can render briefly in the meantime. The error slot winning once meta's retry
    // exhausts is the behaviour under test, not the absence of any earlier flash.
    expect(await screen.findByText("Could not load this figure.", {}, { timeout: 3000 })).toBeInTheDocument()
  })

  it("shows the loading skeleton with aspect classes instead of a px height when sizing is aspect", () => {
    const { container } = mount({ sizing: "aspect" })

    const skeleton = container.querySelector(".animate-pulse")
    expect(skeleton).toHaveClass("aspect-4/3", "min-h-60")
    expect(skeleton).not.toHaveAttribute("style")
  })
})
