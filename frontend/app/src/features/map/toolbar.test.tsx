/**
 * The map toolbar: carrier select, encoding chips + More, and the selection
 * badge. Plain props in (no query behind it any more), so a pure render test
 * suffices - same seam as editor.test.tsx.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { MapGeoResponse } from "@/lib/api/client"
import { EMPTY_MAP_GEO } from "@/test/query-harness"
import type { Channel, ChannelResolution } from "./encoding"
import type { EncodingProps } from "./editor"
import { MapToolbar } from "./toolbar"

const GEO: MapGeoResponse = {
  ...EMPTY_MAP_GEO,
  carriers: [
    { name: "AC", buses: 2, branches: 1 },
    { name: "gas", buses: 1, branches: 0 },
  ],
}

const OFF: Record<Channel, ChannelResolution> = {
  size: { state: "off" },
  buscolor: { state: "off" },
  width: { state: "off" },
  branchcolor: { state: "off" },
  flow: { state: "off" },
}

function encodingProps(overrides: Partial<EncodingProps> = {}): EncodingProps {
  return {
    sources: undefined,
    resolutions: OFF,
    onChannel: vi.fn(),
    pie: true,
    onPie: vi.fn(),
    split: false,
    onSplit: vi.fn(),
    scale: 1,
    onScale: vi.fn(),
    busColormap: "viridis",
    onBusColormap: vi.fn(),
    branchColormap: "viridis",
    onBranchColormap: vi.fn(),
    ...overrides,
  }
}

function renderToolbar(overrides: Partial<React.ComponentProps<typeof MapToolbar>> = {}) {
  const onCarrier = vi.fn()
  const onClearSelection = vi.fn()
  const utils = render(
    <MapToolbar
      carriers={GEO.carriers}
      carrier=""
      onCarrier={onCarrier}
      selectionCount={0}
      onClearSelection={onClearSelection}
      {...encodingProps()}
      {...overrides}
    />,
  )
  return { onCarrier, onClearSelection, ...utils }
}

describe("MapToolbar", () => {
  it("renders carrier options from the geo fixture", async () => {
    renderToolbar()
    await userEvent.click(screen.getByRole("combobox"))
    expect(await screen.findByRole("option", { name: /AC \(2 buses, 1 branches\)/ })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: /gas \(1 buses, 0 branches\)/ })).toBeInTheDocument()
  })

  it("picking a carrier calls onCarrier", async () => {
    const { onCarrier } = renderToolbar()
    await userEvent.click(screen.getByRole("combobox"))
    await userEvent.click(await screen.findByRole("option", { name: /gas/ }))
    expect(onCarrier).toHaveBeenCalledWith("gas")
  })

  it("renders no preset select - only the carrier combobox", () => {
    renderToolbar()
    expect(screen.getAllByRole("combobox")).toHaveLength(1)
    expect(screen.queryByText("Preset")).not.toBeInTheDocument()
    expect(screen.queryByText("Bus metric")).not.toBeInTheDocument()
    expect(screen.queryByText("Branch metric")).not.toBeInTheDocument()
  })

  it("shows no unsolved-network banner", () => {
    renderToolbar()
    expect(screen.queryByText(/No results yet/)).not.toBeInTheDocument()
  })

  it("renders the Size, Width, Flow chips and the More button", () => {
    renderToolbar()
    expect(screen.getByRole("button", { name: "Size" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Width" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Flow" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /More/ })).toBeInTheDocument()
  })

  it("shows the selection badge and clears it", async () => {
    const { onClearSelection } = renderToolbar({ selectionCount: 2 })
    expect(screen.getByText("2 selected")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Clear selection" }))
    expect(onClearSelection).toHaveBeenCalled()
  })

  it("hides the selection badge when nothing is selected", () => {
    renderToolbar({ selectionCount: 0 })
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
  })
})
