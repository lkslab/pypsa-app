import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { MapGeoResponse, MapMetricsResponse } from "@/lib/api/client"
import { MapHoverCard } from "./hover"

const geo: MapGeoResponse = {
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: ["Bus A"],
    bus: ["A"],
    x: [0],
    y: [0],
    country: [null],
    v_nom: [null],
  },
  edges: {
    name: ["L_AB"],
    component: ["Line"],
    carrier: [null],
    loc0: ["Bus A"],
    loc1: ["Bus B"],
    x0: [0],
    y0: [0],
    x1: [10],
    y1: [0],
    capacity: [5],
    length: [10],
  },
}

const metrics: MapMetricsResponse = {
  carrier: "AC",
  has_results: true,
  transmission_carriers: [],
  units: {
    installed_capacity: "MW",
    optimal_capacity: "MW",
    expanded_capacity: "MW",
    capex: "currency",
    nominal_capacity: "MW",
  },
  buses: {
    bus: ["A", "A", "A", "A", "A", "A", "A"],
    carrier: ["wind", "solar", "gas", "coal", "hydro", "battery", "oil"],
    installed_capacity: [700, 600, 500, 400, 300, 200, 100],
    optimal_capacity: [700, 600, 500, 400, 300, 200, 100],
    expanded_capacity: null,
    capex: null,
  },
  branches: {
    component: ["Line"],
    name: ["L_AB"],
    carrier: [null],
    nominal_capacity: [5],
    optimal_capacity: [42],
    expanded_capacity: null,
  },
}

const colorFor = (c: string) => `color-${c}`
const nameFor = (c: string) => c.toUpperCase()

describe("MapHoverCard", () => {
  it("renders a bus target's name and up to 6 signed breakdown rows with formatted values", () => {
    render(
      <MapHoverCard
        target={{ kind: "bus", index: 0 }}
        geo={geo}
        metrics={metrics}
        metric="optimal_capacity"
        branchVals={[42]}
        unit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
      />,
    )
    expect(screen.getByText("Bus A")).toBeInTheDocument()
    // 7 carriers in the fixture, capped to 6 rows
    expect(screen.getAllByText(/^\d+(\.\d+)? MW$/)).toHaveLength(6)
    expect(screen.getByText("WIND")).toBeInTheDocument()
    expect(screen.getByText("700 MW")).toBeInTheDocument()
    expect(screen.queryByText("OIL")).not.toBeInTheDocument()
  })

  it("renders an edge target's name, endpoints and metric value", () => {
    render(
      <MapHoverCard
        target={{ kind: "edge", index: 0 }}
        geo={geo}
        metrics={metrics}
        metric="optimal_capacity"
        branchVals={[42]}
        unit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
      />,
    )
    expect(screen.getByText("L_AB")).toBeInTheDocument()
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.getByText("42 MW")).toBeInTheDocument()
  })

  it("renders a dash for an edge with no matching branch value, without recomputing the join", () => {
    render(
      <MapHoverCard
        target={{ kind: "edge", index: 0 }}
        geo={geo}
        metrics={metrics}
        metric="optimal_capacity"
        branchVals={[null]}
        unit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
      />,
    )
    expect(screen.getByText("–")).toBeInTheDocument()
  })
})
