/**
 * MapPalette wires third-party menu and popover primitives together, which is
 * exactly where a wrong nesting throws only once the user opens it (Base UI's
 * GroupLabel-without-Group error). Pinned here so that class of bug shows up
 * in CI instead of in the browser.
 */
import { render, renderHook, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useBasemap } from "@/components/map"
import { useBasemapStore } from "@/components/map/basemap"
import { testQueryClient, wrapper } from "@/test/query-harness"
import { TooltipProvider } from "@/components/ui/tooltip"
import { branchKeys } from "./layers/scene"
import { MapPalette } from "./palette"
import type { MapGeoResponse } from "@/lib/api/client"

const GEO: MapGeoResponse = {
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: { name: [], bus: [], x: [], y: [], country: [], v_nom: [] },
  edges: {
    name: ["L_AB", "K_CD"],
    component: ["Line", "Link"],
    carrier: [null, "H2"],
    loc0: ["A", "C"],
    loc1: ["B", "D"],
    x0: [0, 0],
    y0: [0, 0],
    x1: [1, 1],
    y1: [1, 1],
    length: [1, 1],
    geometry: [null, null],
  },
}

const renderPalette = (overrides: Partial<Parameters<typeof MapPalette>[0]> = {}) => {
  const Wrapper = wrapper(testQueryClient())
  return render(
    <Wrapper>
      <TooltipProvider>
        <MapPalette
          mode="pan"
          onMode={vi.fn()}
          onFit={vi.fn()}
          search={{ query: "", onQuery: vi.fn(), hits: [], onPick: vi.fn() }}
          layers={{
            keys: branchKeys(GEO),
            hidden: new Set(),
            onToggle: vi.fn(),
            hasGeometry: false,
            geometry: false,
            onGeometry: vi.fn(),
          }}
          {...overrides}
        />
      </TooltipProvider>
    </Wrapper>,
  )
}

// The first test picks through the real, persisted store; without this the pick would leak into the later radios.
beforeEach(() => {
  localStorage.clear()
  useBasemapStore.setState({ basemap: null })
})

describe("MapPalette layers menu", () => {
  it("renders the three basemap radios and picks into the basemap store", async () => {
    const user = userEvent.setup()
    renderPalette()

    await user.click(screen.getByRole("button", { name: "Layers" }))

    expect(await screen.findAllByRole("menuitemradio")).toHaveLength(3)
    expect(screen.getByRole("menuitemradio", { name: "Light" })).toHaveAttribute("aria-checked", "true")
    await user.click(screen.getByRole("menuitemradio", { name: "Dark" }))
    expect(renderHook(() => useBasemap()).result.current).toMatchObject({ basemap: "dark", explicit: true })
  })

  it("opens without throwing and lists the basemap label and branch-key checkboxes", async () => {
    const user = userEvent.setup()
    renderPalette()

    await user.click(screen.getByRole("button", { name: "Layers" }))

    expect(await screen.findByText("Basemap")).toBeInTheDocument()
    expect(screen.getByRole("menuitemcheckbox", { name: "Line" })).toBeInTheDocument()
    expect(screen.getByRole("menuitemcheckbox", { name: "Link · H2" })).toBeInTheDocument()
    expect(screen.getByRole("menuitemradio", { name: "Light" })).toBeInTheDocument()
  })

  it("omits the real line paths item when hasGeometry is false", async () => {
    const user = userEvent.setup()
    renderPalette()

    await user.click(screen.getByRole("button", { name: "Layers" }))

    expect(await screen.findByText("Basemap")).toBeInTheDocument()
    expect(screen.queryByRole("menuitemcheckbox", { name: "Real line paths" })).not.toBeInTheDocument()
  })

  it("shows the real line paths item checked per geometry when hasGeometry is true", async () => {
    const user = userEvent.setup()
    renderPalette({
      layers: {
        keys: branchKeys(GEO),
        hidden: new Set(),
        onToggle: vi.fn(),
        hasGeometry: true,
        geometry: true,
        onGeometry: vi.fn(),
      },
    })

    await user.click(screen.getByRole("button", { name: "Layers" }))

    expect(await screen.findByRole("menuitemcheckbox", { name: "Real line paths" })).toHaveAttribute(
      "aria-checked",
      "true",
    )
  })

  it("toggles onGeometry with the flipped value", async () => {
    const user = userEvent.setup()
    const onGeometry = vi.fn()
    renderPalette({
      layers: {
        keys: branchKeys(GEO),
        hidden: new Set(),
        onToggle: vi.fn(),
        hasGeometry: true,
        geometry: false,
        onGeometry,
      },
    })

    await user.click(screen.getByRole("button", { name: "Layers" }))
    await user.click(await screen.findByRole("menuitemcheckbox", { name: "Real line paths" }))

    expect(onGeometry).toHaveBeenCalledWith(true)
  })
})

describe("MapPalette search popover", () => {
  it("caps the shown hits at 8 even when more are passed", async () => {
    const user = userEvent.setup()
    const hits = Array.from({ length: 12 }, (_, i) => `bus-${i}`)
    renderPalette({ search: { query: "bus", onQuery: vi.fn(), hits, onPick: vi.fn() } })

    await user.click(screen.getByRole("button", { name: "Search buses" }))

    expect(await screen.findByText("bus-0")).toBeInTheDocument()
    expect(screen.getByText("bus-7")).toBeInTheDocument()
    expect(screen.queryByText("bus-8")).not.toBeInTheDocument()
    expect(screen.queryByText("bus-11")).not.toBeInTheDocument()
  })
})
