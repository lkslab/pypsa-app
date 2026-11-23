/** The map dialog over a stateful fake maplibre and a fake deck overlay. */
import { useState } from "react"
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch } from "@/test/query-harness"
import { fixture } from "../compilers/test-fixtures"
import { isInputPayload, type InputPayload } from "./scene"
import MapDialog from "./MapDialog"

const fake = vi.hoisted(() => ({
  overlayProps: {} as Record<string, unknown>,
  webgl2: true,
}))

vi.mock("maplibre-gl", () => {
  class FakeMap {
    dragPan = { enable: () => {}, disable: () => {} }
    on() {
      return this
    }
    off() {
      return this
    }
    addControl() {
      return this
    }
    setStyle() {
      return this
    }
    resize() {
      return this
    }
    remove() {}
    fitBounds() {
      return this
    }
    jumpTo() {
      return this
    }
    flyTo() {
      return this
    }
    getStyle() {
      return { layers: [] }
    }
    isStyleLoaded() {
      return false
    }
    getZoom() {
      return 2
    }
    getCenter() {
      return { lng: 0, lat: 0 }
    }
    getBounds() {
      return {
        toArray: () => [
          [-180, -90],
          [180, 90],
        ],
      }
    }
    unproject() {
      return { lng: 0, lat: 0 }
    }
  }
  return { Map: FakeMap, setWorkerUrl: () => {} }
})

vi.mock("@deck.gl/mapbox", () => {
  class FakeMapboxOverlay {
    setProps(props: Record<string, unknown>) {
      Object.assign(fake.overlayProps, props)
    }
  }
  return { MapboxOverlay: FakeMapboxOverlay }
})

vi.mock("@/components/map/webgl", () => ({ webgl2Available: () => fake.webgl2 }))

function payloadOf(name: string): InputPayload {
  const payload = fixture(name)
  if (!isInputPayload(payload)) throw new Error(`${name} is not an input payload`)
  return payload
}

const hover = (layer: string, object: unknown, extra: Record<string, unknown> = {}) =>
  act(() => {
    const onHover = fake.overlayProps.onHover as (info: unknown) => void
    onHover({ layer: { id: layer }, object, x: 40, y: 30, ...extra })
  })

function open(payload: InputPayload, onOpenChange = vi.fn()) {
  const view = renderApp(
    <MapDialog open onOpenChange={onOpenChange} payload={payload} title="Capacity map" />,
    { stub: stubFetch() },
  )
  return { ...view, onOpenChange }
}

beforeEach(() => {
  // jsdom has no ImageData, and the raster layer only wraps the pixels in one.
  vi.stubGlobal(
    "ImageData",
    class {
      data: Uint8ClampedArray
      width: number
      height: number
      constructor(data: Uint8ClampedArray, width: number, height: number) {
        this.data = data
        this.width = width
        this.height = height
      }
    },
  )
  fake.overlayProps = {}
  fake.webgl2 = true
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => 400)
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => 300)
})

describe("MapDialog over a grid", () => {
  it("shows the title, the file chip, the credit, the legend and its hint", () => {
    open(payloadOf("grid.cells"))
    expect(screen.getByText("Capacity map")).toBeInTheDocument()
    expect(screen.getByText("cells.nc")).toBeInTheDocument()
    expect(screen.getByText("Synthetic data")).toBeInTheDocument()
    expect(screen.getByText("Wind capacity factor")).toBeInTheDocument()
    expect(screen.getByText(/1° cells/)).toBeInTheDocument()
  })

  it("shows a hover card with the cell's place and value", () => {
    open(payloadOf("grid.cells"))
    hover("raster:grid", null, { bitmap: { pixel: [0, 0] } })
    expect(screen.getByText("6.50°E, 52.50°N")).toBeInTheDocument()
    expect(screen.getByTestId("map-hover")).toHaveTextContent(/\d/)
    hover("raster:grid", null, { layer: null })
    expect(screen.queryByText("6.50°E, 52.50°N")).not.toBeInTheDocument()
  })
})

describe("MapDialog over points", () => {
  it("shows category swatches and a feature hover with its value", () => {
    const payload = payloadOf("geometry.points")
    open(payload)
    expect(
      screen.getByTestId("map-legend").querySelectorAll("[data-swatch]").length,
    ).toBeGreaterThan(0)
    hover("shapes", { properties: { id: "0" } })
    const card = screen.getByTestId("map-hover")
    expect(card).toHaveTextContent("Alder")
    expect(card).toHaveTextContent("MW")
  })
})

describe("MapDialog frame", () => {
  it("shows the WebGL2 notice when there is no context", () => {
    fake.webgl2 = false
    open(payloadOf("grid.cells"))
    expect(screen.getByText(/The map needs WebGL2/)).toBeInTheDocument()
  })

  it("closes on Escape", async () => {
    const { onOpenChange } = open(payloadOf("grid.cells"))
    await userEvent.keyboard("{Escape}")
    expect(onOpenChange).toHaveBeenCalledTimes(1)
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("closes on the close button and unmounts the body", async () => {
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
    expect(await screen.findByTestId("map-legend")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /close/i }))
    await waitFor(() => expect(screen.queryByTestId("map-legend")).not.toBeInTheDocument())
  })
})
