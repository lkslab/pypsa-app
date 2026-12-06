/** The map dialog over a recording stand-in for the engine. */
import { useState } from "react"
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MapCanvasProps, ScenePick } from "@/components/map"
import { renderApp, stubFetch } from "@/test/query-harness"
import { fixture } from "@/features/charts/compilers/test-fixtures"
import { isMapPayload, type MapPayload } from "@/features/charts"
import MapDialog from "./MapDialog"

const canvas = vi.hoisted(() => ({ props: null as MapCanvasProps | null }))

vi.mock("@/components/map", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/components/map")>()
  return {
    ...original,
    MapCanvas: (props: MapCanvasProps) => {
      canvas.props = props
      return <div data-testid="map-canvas">{props.children}</div>
    },
  }
})

function payloadOf(name: string): MapPayload {
  const payload = fixture(name)
  if (!isMapPayload(payload)) throw new Error(`${name} is not a map payload`)
  return payload
}

const hover = (picks: ScenePick[] | null) =>
  act(() => {
    canvas.props!.onHover(picks && picks[0] ? { pick: picks[0], picks, x: 40, y: 30 } : null)
  })

function open(payload: MapPayload, onOpenChange = vi.fn()) {
  const view = renderApp(
    <MapDialog open onOpenChange={onOpenChange} payload={payload} title="Capacity map" />,
    { stub: stubFetch() },
  )
  return { ...view, onOpenChange }
}

beforeEach(() => {
  canvas.props = null
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => 1000)
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => 300)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe("MapDialog row", () => {
  it("shows the one static row: title, file, opacity, legend and origin", () => {
    open(payloadOf("grid.cells"))
    const row = screen.getByRole("listitem")
    expect(row).toHaveTextContent("Capacity map")
    expect(row).toHaveTextContent("cells.nc")
    expect(within(row).getByRole("slider")).toBeInTheDocument()
    expect(row).toHaveTextContent("Wind capacity factor")
    expect(row).toHaveTextContent(/1° cells/)
    expect(row).toHaveTextContent("Synthetic data")
    expect(screen.getAllByRole("listitem")).toHaveLength(1)
  })

  it("renders the origin line only when the payload has a credit", () => {
    const { unmount } = open(payloadOf("grid.cells"))
    expect(screen.getByText("Synthetic data")).toHaveAttribute("data-origin")
    unmount()
    const { credit: _credit, ...rest } = payloadOf("grid.cells") as MapPayload & {
      credit?: string
    }
    open(rest as MapPayload)
    expect(screen.queryByText("Synthetic data")).not.toBeInTheDocument()
    expect(screen.getByRole("listitem").querySelector("[data-origin]")).toBeNull()
  })

  it("has no grip, eye, remove or reorder", () => {
    open(payloadOf("grid.cells"))
    expect(screen.queryByRole("button", { name: /Reorder/ })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^(Hide|Show) Capacity/ })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Remove/ })).not.toBeInTheDocument()
  })

  it("hands the engine the one layer with the stage's interleaved multi-pick scene", () => {
    open(payloadOf("grid.cells"))
    expect(canvas.props!.interleaved).toBe(true)
    expect(canvas.props!.groups![0]!.pick).toBe("stack")
    expect(canvas.props!.viewport).toBeNull()
    expect(canvas.props!.groups![0]!.scene.rasters).toHaveLength(1)
  })
})

describe("MapDialog hover and palette", () => {
  it("shows the layer's block at the cursor over a grid", () => {
    open(payloadOf("grid.cells"))
    hover([{ kind: "cell", id: "grid", layer: "dialog", column: 0, row: 0 }])
    const card = screen.getByTestId("map-hover")
    expect(card).toHaveTextContent("Capacity map")
    expect(card).toHaveTextContent("6.50°E, 52.50°N")
    hover(null)
    expect(screen.queryByTestId("map-hover")).not.toBeInTheDocument()
  })

  it("shows a feature hover over points", () => {
    open(payloadOf("geometry.points"))
    hover([{ kind: "shape", id: "0", layer: "dialog" }])
    const card = screen.getByTestId("map-hover")
    expect(card).toHaveTextContent("Alder")
    expect(card).toHaveTextContent("MW")
  })

  it("has the palette's Fit and Basemap, and Show layers only once the panel is closed", async () => {
    open(payloadOf("grid.cells"))
    expect(screen.getByRole("button", { name: "Fit" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Basemap" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Show layers" })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Close layers" }))
    expect(await screen.findByRole("button", { name: "Show layers" })).toBeInTheDocument()
    expect(screen.queryByRole("listitem")).not.toBeInTheDocument()
  })

  it("feeds the slider's opacity back into the scene", async () => {
    open(payloadOf("grid.cells"))
    const slider = screen.getByRole("slider")
    const before = JSON.stringify(canvas.props!.groups![0]!.scene.rasters.map((r) => r.alpha))
    slider.focus()
    await userEvent.keyboard("{ArrowLeft}")
    expect(JSON.stringify(canvas.props!.groups![0]!.scene.rasters.map((r) => r.alpha))).not.toBe(
      before,
    )
  })
})

describe("MapDialog narrow frame", () => {
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => 500)
  })

  it("collapses the panel to a sheet that reopens from Show layers", async () => {
    open(payloadOf("grid.cells"))
    expect(screen.queryByRole("listitem")).not.toBeInTheDocument()
    await userEvent.click(await screen.findByRole("button", { name: "Show layers" }))
    expect(await screen.findByRole("listitem")).toHaveTextContent("Capacity map")
    expect(screen.queryByRole("button", { name: "Show layers" })).not.toBeInTheDocument()
  })
})

describe("MapDialog frame", () => {
  it("closes on Escape", async () => {
    const { onOpenChange } = open(payloadOf("grid.cells"))
    await userEvent.keyboard("{Escape}")
    expect(onOpenChange).toHaveBeenCalledTimes(1)
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("closes on the dialog's close button and unmounts the body", async () => {
    function Host() {
      const [shown, setShown] = useState(true)
      return (
        <MapDialog
          open={shown}
          onOpenChange={setShown}
          payload={payloadOf("grid.cells")}
          title="x"
        />
      )
    }
    renderApp(<Host />, { stub: stubFetch() })
    expect(await screen.findByText("Wind capacity factor")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /^close$/i }))
    await waitFor(() => expect(screen.queryByText("Wind capacity factor")).not.toBeInTheDocument())
  })
})
