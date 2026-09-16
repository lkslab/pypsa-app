/**
 * The figure gallery: one section per row the backend serves, one card per
 * variant, and a variant's render failure shown under its card rather than
 * posted to any session.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { FigureGalleryPanel } from "./FigureGalleryPanel"

const dispose = vi.fn()
const resize = vi.fn()
const dispatchAction = vi.fn()
const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose, resize, dispatchAction, getDataURL: vi.fn() }))

vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

afterEach(() => {
  vi.clearAllMocks()
})

const VALID_SPEC = {
  version: 1,
  option: {
    dataset: [{ id: "d" }],
    xAxis: { type: "category" },
    yAxis: { type: "value" },
    series: [{ type: "bar", name: "onwind", datasetId: "d", encode: { x: "carrier", y: "gw" } }],
  },
  datasets: { d: { columns: ["carrier", "gw"], rows: [["onwind", 12.5]] } },
}

const UNRESOLVED_SPEC = {
  version: 1,
  option: { dataset: [{ id: "missing" }], series: [] },
  datasets: {},
}

describe("FigureGalleryPanel", () => {
  it("renders one section per row and one card per variant", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/figures/gallery", [
      {
        name: "fig-result",
        description: "The scenario comparison.",
        variants: [
          { label: "Two scenarios", quirk: "The intended shape.", validated: true, spec: VALID_SPEC },
          { label: "Six scenarios", quirk: "Legend crowding.", validated: true, spec: VALID_SPEC },
        ],
      },
      {
        name: "fig-capacity-map",
        description: "Stacked bars per region.",
        variants: [{ label: "Four regions", quirk: "Fine.", validated: true, spec: VALID_SPEC }],
      },
    ])

    render(<FigureGalleryPanel />, { wrapper: wrapper(testQueryClient()) })

    await waitFor(() => expect(screen.getByText("fig-result (2)")).toBeInTheDocument())
    expect(screen.getByText("fig-capacity-map (1)")).toBeInTheDocument()
    expect(screen.getByText("The scenario comparison.")).toBeInTheDocument()
    expect(screen.getAllByTestId("gallery-card")).toHaveLength(3)
    expect(screen.getByText("Legend crowding.")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalledTimes(3))
  })

  it("shows a variant's render failure under its card and posts nothing", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/figures/gallery", [
      {
        name: "render failures",
        description: "What the chat shows when a figure cannot render.",
        variants: [
          { label: "Unresolved dataset id", quirk: "Slipped past the server.", validated: false, spec: UNRESOLVED_SPEC },
        ],
      },
    ])

    render(<FigureGalleryPanel />, { wrapper: wrapper(testQueryClient()) })

    await waitFor(() =>
      expect(screen.getByTestId("gallery-failure")).toHaveTextContent('figure references unknown dataset "missing"'),
    )
    expect(screen.getByText("not validated")).toBeInTheDocument()
    expect(screen.getByText("Could not load this figure.")).toBeInTheDocument()
    expect(fetch.requests.some((r) => r.path.endsWith("render-failure"))).toBe(false)
  })
})
