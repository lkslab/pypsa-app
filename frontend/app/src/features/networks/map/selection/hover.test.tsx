import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { MapGeoResponse } from "@/lib/api/types"
import { MapHoverCard } from "./hover"
import type { BusTable } from "../data/tables"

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
    length: [10],
    geometry: [null],
  },
}

const busTable: BusTable = {
  bus: ["A", "A", "A", "A", "A", "A", "A"],
  carrier: ["wind", "solar", "gas", "coal", "hydro", "battery", "oil"],
  value: [700, 600, 500, 400, 300, 200, 100],
}

const colorFor = (c: string) => `color-${c}`
const nameFor = (c: string) => c.toUpperCase()

describe("MapHoverCard", () => {
  it("renders a bus target's name and up to 6 signed breakdown rows with formatted values", () => {
    render(
      <MapHoverCard
        target={{ kind: "bus", index: 0 }}
        geo={geo}
        busTable={busTable}
        branchVals={[42]}
        flowVals={null}
        busUnit="MW"
        branchUnit="MW"
        flowUnit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
        frame={{ width: 300, height: 200 }}
        x={0}
        y={0}
      />,
    )
    expect(screen.getByText("Bus A")).toBeInTheDocument()
    // 7 carriers in the fixture, capped to 6 rows
    expect(screen.getAllByText(/^\d+(\.\d+)? MW$/)).toHaveLength(6)
    expect(screen.getByText("WIND")).toBeInTheDocument()
    expect(screen.getByText("700 MW")).toBeInTheDocument()
    expect(screen.queryByText("OIL")).not.toBeInTheDocument()
  })

  it("renders an edge target's name, endpoints and width value", () => {
    render(
      <MapHoverCard
        target={{ kind: "edge", index: 0 }}
        geo={geo}
        busTable={busTable}
        branchVals={[42]}
        flowVals={null}
        busUnit="MW"
        branchUnit="MW"
        flowUnit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
        frame={{ width: 300, height: 200 }}
        x={0}
        y={0}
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
        busTable={busTable}
        branchVals={[null]}
        flowVals={null}
        busUnit="MW"
        branchUnit="MW"
        flowUnit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
        frame={{ width: 300, height: 200 }}
        x={0}
        y={0}
      />,
    )
    expect(screen.getByText("–")).toBeInTheDocument()
  })

  it("omits the width line entirely when branchVals is null (width channel off), unlike a present-but-null value", () => {
    render(
      <MapHoverCard
        target={{ kind: "edge", index: 0 }}
        geo={geo}
        busTable={busTable}
        branchVals={null}
        flowVals={null}
        busUnit="MW"
        branchUnit="MW"
        flowUnit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
        frame={{ width: 300, height: 200 }}
        x={0}
        y={0}
      />,
    )
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.queryByText("–")).not.toBeInTheDocument()
    expect(screen.queryByText(/MW$/)).not.toBeInTheDocument()
  })

  it("shows the width value without a flow line when flowVals is null", () => {
    render(
      <MapHoverCard
        target={{ kind: "edge", index: 0 }}
        geo={geo}
        busTable={busTable}
        branchVals={[42]}
        flowVals={null}
        busUnit="MW"
        branchUnit="MW"
        flowUnit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
        frame={{ width: 300, height: 200 }}
        x={0}
        y={0}
      />,
    )
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.getByText("42 MW")).toBeInTheDocument()
    // Only the width value renders - no separate flow line.
    expect(screen.getAllByText(/MW$/)).toHaveLength(1)
  })

  it("shows loc0 -> loc1 and a flow line for a positive flow", () => {
    render(
      <MapHoverCard
        target={{ kind: "edge", index: 0 }}
        geo={geo}
        busTable={busTable}
        branchVals={[42]}
        flowVals={[7]}
        busUnit="MW"
        branchUnit="MW"
        flowUnit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
        frame={{ width: 300, height: 200 }}
        x={0}
        y={0}
      />,
    )
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.getByText("42 MW")).toBeInTheDocument()
    expect(screen.getByText("7 MW")).toBeInTheDocument()
  })

  it("flips to loc1 -> loc0 and shows the absolute value for a negative flow", () => {
    render(
      <MapHoverCard
        target={{ kind: "edge", index: 0 }}
        geo={geo}
        busTable={busTable}
        branchVals={[42]}
        flowVals={[-7]}
        busUnit="MW"
        branchUnit="MW"
        flowUnit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
        frame={{ width: 300, height: 200 }}
        x={0}
        y={0}
      />,
    )
    expect(screen.getByText("Bus B → Bus A")).toBeInTheDocument()
    expect(screen.getByText("7 MW")).toBeInTheDocument()
  })
})

describe("MapHoverCard placement", () => {
  const renderAt = (x: number, y: number) =>
    render(
      <MapHoverCard
        target={{ kind: "edge", index: 0 }}
        geo={geo}
        busTable={undefined}
        branchVals={null}
        flowVals={null}
        busUnit="MW"
        branchUnit="MW"
        flowUnit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
        frame={{ width: 300, height: 200 }}
        x={x}
        y={y}
      />,
    )

  it("gets no translate in the frame's top-left half", () => {
    renderAt(10, 10)
    const card = screen.getByTestId("map-hover")
    expect(card).not.toHaveClass("-translate-x-full")
    expect(card).not.toHaveClass("-translate-y-full")
  })

  it("flips left past the frame's right half", () => {
    renderAt(200, 10)
    const card = screen.getByTestId("map-hover")
    expect(card).toHaveClass("-translate-x-full")
    expect(card).not.toHaveClass("-translate-y-full")
  })

  it("flips up past the frame's bottom half", () => {
    renderAt(10, 150)
    const card = screen.getByTestId("map-hover")
    expect(card).toHaveClass("-translate-y-full")
    expect(card).not.toHaveClass("-translate-x-full")
  })
})
