/**
 * The map lens' inspector panel: one bus, one branch, or a multi-location set.
 * Plain render tests for the three targets, plus one harness-backed test for
 * the "Show in tables" tab-store patch (the shape MapView wires it to) and one
 * for the panel's absence from its parent's conditional composition.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { TabProvider } from "@/stores/tab-providers"
import { useSetTabState } from "@/stores/tab-context"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import type { MapGeoResponse, MapMetricsResponse } from "@/lib/api/client"
import { MapInspector, type InspectorTarget } from "./inspector"
import { metricsBusTable } from "./model"

const geo: MapGeoResponse = {
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: ["Bus A", "Bus B", "Bus C"],
    bus: ["A", "B", "C"],
    x: [0, 1, 2],
    y: [0, 0, 0],
    country: ["DE", "FR", null],
    v_nom: [380, 220, null],
  },
  edges: {
    name: ["L1", "L2", "L3", "L4", "L5", "L6", "L7"],
    component: Array(7).fill("Line"),
    carrier: Array(7).fill("AC"),
    loc0: Array(7).fill("Bus A"),
    loc1: Array(7).fill("Bus B"),
    x0: Array(7).fill(0),
    y0: Array(7).fill(0),
    x1: Array(7).fill(1),
    y1: Array(7).fill(0),
    capacity: Array(7).fill(1),
    length: Array(7).fill(100),
    geometry: Array(7).fill(null),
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
    bus: ["A", "A", "B"],
    carrier: ["wind", "gas", "wind"],
    installed_capacity: [100, 50, 80],
    optimal_capacity: [120, 40, 90],
    expanded_capacity: [20, -10, 10],
    capex: [1000, 500, 800],
  },
  branches: {
    component: Array(7).fill("Line"),
    name: ["L1", "L2", "L3", "L4", "L5", "L6", "L7"],
    carrier: Array(7).fill("AC"),
    nominal_capacity: Array(7).fill(100),
    optimal_capacity: Array(7).fill(150),
    expanded_capacity: Array(7).fill(50),
  },
}

const colorFor = (c: string) => `color-${c}`
const nameFor = (c: string) => c.toUpperCase()

const baseProps = {
  geo,
  metrics,
  busTable: metricsBusTable(metrics, "optimal_capacity"),
  flowVals: null,
  split: false,
  busUnit: "MW",
  flowUnit: "MW",
  colorFor,
  nameFor,
  onSelect: () => {},
  onClose: () => {},
  onShowInTables: () => {},
}

describe("MapInspector bus target", () => {
  it("renders the meta line, total, breakdown rows and the touching-branches list", () => {
    render(<MapInspector {...baseProps} target={{ kind: "bus", index: 0 }} />)

    expect(screen.getByText("Bus A")).toBeInTheDocument()
    expect(screen.getByText("A · AC · 380 kV · DE")).toBeInTheDocument()
    // optimal_capacity for bus A: 120 (wind) + 40 (gas) = 160
    expect(screen.getByText("160 MW")).toBeInTheDocument()
    expect(screen.getByText("WIND")).toBeInTheDocument()
    expect(screen.getByText("120 MW")).toBeInTheDocument()
    expect(screen.getByText("GAS")).toBeInTheDocument()
    expect(screen.getByText("40 MW")).toBeInTheDocument()
    // 7 edges touch Bus A, capped at 6 with an overflow count.
    expect(screen.getByText("L1")).toBeInTheDocument()
    expect(screen.getByText("L6")).toBeInTheDocument()
    expect(screen.queryByText("L7")).not.toBeInTheDocument()
    expect(screen.getByText("+1 more")).toBeInTheDocument()
  })

  it("omits the total line, rather than a bare 0, when no size source is bound", () => {
    render(<MapInspector {...baseProps} busTable={undefined} target={{ kind: "bus", index: 0 }} />)
    expect(screen.getByText("Bus A")).toBeInTheDocument()
    expect(screen.queryByText("0 MW")).not.toBeInTheDocument()
    expect(screen.queryByText("By carrier")).not.toBeInTheDocument()
  })

  it("calls onClose when the close button is clicked", async () => {
    let closed = false
    render(<MapInspector {...baseProps} target={{ kind: "bus", index: 0 }} onClose={() => (closed = true)} />)
    await userEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(closed).toBe(true)
  })
})

describe("MapInspector branch target", () => {
  it("renders the route and metric rows, and its action carries the edge's component", async () => {
    let called: [string, string] | null = null
    render(
      <MapInspector
        {...baseProps}
        target={{ kind: "branch", index: 0 }}
        onShowInTables={(component, row) => (called = [component, row])}
      />,
    )

    expect(screen.getByText("L1")).toBeInTheDocument()
    expect(screen.getByText("Line")).toBeInTheDocument()
    expect(screen.getByText("AC")).toBeInTheDocument()
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.getByText("100 km")).toBeInTheDocument()
    expect(screen.getByText("100 MW")).toBeInTheDocument()
    expect(screen.getByText("150 MW")).toBeInTheDocument()
    expect(screen.getByText("50 MW")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Show in tables" }))
    expect(called).toEqual(["Line", "L1"])
  })

  it("renders nominal only, without crashing, when the network is unsolved (optimal/expanded columns are absent)", () => {
    // has_results: false means the backend omits the results-only branch
    // columns entirely (model.ts's branchColumn throws on a missing column),
    // so the panel must not request them.
    const unsolved: MapMetricsResponse = {
      ...metrics,
      has_results: false,
      branches: { ...metrics.branches, optimal_capacity: null, expanded_capacity: null },
    }
    render(<MapInspector {...baseProps} metrics={unsolved} target={{ kind: "branch", index: 0 }} />)
    expect(screen.getByText("L1")).toBeInTheDocument()
    expect(screen.getByText("100 MW")).toBeInTheDocument()
    expect(screen.queryByText("150 MW")).not.toBeInTheDocument()
  })

  it("formats capacity rows with the metrics payload's own per-metric units, regardless of the width channel", () => {
    // The width channel could be bound to any column (currency, km, ...) -
    // nominal/optimal/expanded must still take their unit from
    // metrics.units.<metric>, never from that unrelated channel.
    const mixedUnits: MapMetricsResponse = {
      ...metrics,
      units: { ...metrics.units, nominal_capacity: "km", optimal_capacity: "currency" },
    }
    render(<MapInspector {...baseProps} metrics={mixedUnits} target={{ kind: "branch", index: 0 }} />)
    // Both the Length row (geo) and the Nominal row (metrics, now "km") read "100 km".
    expect(screen.getAllByText("100 km")).toHaveLength(2)
    // formatCurrency renders a bare compact number, no unit suffix.
    expect(screen.getByText("150")).toBeInTheDocument()
    // expanded_capacity is still "MW" in mixedUnits.
    expect(screen.getByText("50 MW")).toBeInTheDocument()
  })
})

describe("MapInspector split bus panel", () => {
  it("renders Supply and Withdrawal sections with subtotals and the net total", () => {
    // two carriers per side, so a section's subtotal never coincides with one of its own rows
    const splitBusTable = {
      bus: ["A", "A", "A", "A"],
      carrier: ["wind", "solar", "gas", "coal"],
      value: [70, 50, -25, -15],
    }
    render(<MapInspector {...baseProps} busTable={splitBusTable} split={true} target={{ kind: "bus", index: 0 }} />)

    expect(screen.getByText("Supply")).toBeInTheDocument()
    expect(screen.getByText("Withdrawal")).toBeInTheDocument()
    expect(screen.getByText("WIND")).toBeInTheDocument()
    expect(screen.getByText("70 MW")).toBeInTheDocument()
    expect(screen.getByText("SOLAR")).toBeInTheDocument()
    expect(screen.getByText("50 MW")).toBeInTheDocument()
    expect(screen.getByText("GAS")).toBeInTheDocument()
    expect(screen.getByText("25 MW")).toBeInTheDocument()
    expect(screen.getByText("COAL")).toBeInTheDocument()
    expect(screen.getByText("15 MW")).toBeInTheDocument()
    // supply subtotal 70+50=120, withdrawal subtotal (absolute) 25+15=40
    expect(screen.getByText("120 MW")).toBeInTheDocument()
    // net total: 120 supply - 40 withdrawal
    expect(screen.getByText("80 MW")).toBeInTheDocument()
  })
})

describe("MapInspector branch panel Flow row", () => {
  it("renders the Flow row's direction and value for a positive flow", () => {
    render(
      <MapInspector
        {...baseProps}
        flowVals={[15, 0, 0, 0, 0, 0, 0]}
        target={{ kind: "branch", index: 0 }}
      />,
    )
    expect(screen.getByText("Flow")).toBeInTheDocument()
    // Route and Flow both read "Bus A → Bus B" for a positive (unreversed) flow.
    expect(screen.getAllByText("Bus A → Bus B")).toHaveLength(2)
    expect(screen.getByText("15 MW")).toBeInTheDocument()
  })

  it("flips the Flow row's direction for a negative flow and shows the absolute value", () => {
    render(
      <MapInspector
        {...baseProps}
        flowVals={[-15, 0, 0, 0, 0, 0, 0]}
        target={{ kind: "branch", index: 0 }}
      />,
    )
    expect(screen.getByText("Bus B → Bus A")).toBeInTheDocument()
    expect(screen.getByText("15 MW")).toBeInTheDocument()
  })

  it("omits the Flow row when flowVals is null", () => {
    render(<MapInspector {...baseProps} target={{ kind: "branch", index: 0 }} />)
    expect(screen.queryByText("Flow")).not.toBeInTheDocument()
  })
})

describe("MapInspector set target", () => {
  it("renders the count, aggregate rows and the location list, and a location click calls onSelect", async () => {
    let selected: string | null = null
    render(
      <MapInspector
        {...baseProps}
        target={{ kind: "set", locations: ["Bus A", "Bus B"] }}
        onSelect={(loc) => (selected = loc)}
      />,
    )

    expect(screen.getByText("2 buses selected")).toBeInTheDocument()
    // aggregate across A and B: wind 120+90=210, gas 40
    expect(screen.getByText("WIND")).toBeInTheDocument()
    expect(screen.getByText("210 MW")).toBeInTheDocument()
    expect(screen.getByText("GAS")).toBeInTheDocument()
    expect(screen.getByText("40 MW")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Bus A" }))
    expect(selected).toBe("Bus A")
  })
})

describe("MapInspector absence", () => {
  function Composed({ target }: { target: InspectorTarget | null }) {
    return (
      <div>
        <div>map</div>
        {target && <MapInspector {...baseProps} target={target} />}
      </div>
    )
  }

  it("is absent from the parent's conditional when nothing is selected", () => {
    const { rerender } = render(<Composed target={null} />)
    expect(screen.queryByRole("button", { name: "Close" })).not.toBeInTheDocument()

    rerender(<Composed target={{ kind: "bus", index: 0 }} />)
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument()
  })
})

describe("MapInspector show-in-tables tab store patch", () => {
  const KEY = "network:n1"

  function ShowInTablesHarness({ target }: { target: InspectorTarget }) {
    const setState = useSetTabState()
    const onShowInTables = (component: string, row: string) =>
      setState({ section: "tables", component, row, [`tables:${component}`]: { search: row, offset: 0 } })
    return <MapInspector {...baseProps} target={target} onShowInTables={onShowInTables} />
  }

  it("switches the lens to tables, selects the row and seeds the table's search", async () => {
    const entry: TabEntry = { key: KEY, desc: { kind: "network", path: "n1" }, state: {} }
    useTabStore.setState({
      projects: { p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" } },
      activeProjectId: "p1",
    })

    render(
      <TabProvider groupId="g1" entry={entry} isFocused>
        <ShowInTablesHarness target={{ kind: "bus", index: 0 }} />
      </TabProvider>,
    )

    await userEvent.click(screen.getByRole("button", { name: "Show in tables" }))

    const state = useTabStore.getState().projects.p1?.groups[0].entries[0].state
    expect(state?.section).toBe("tables")
    expect(state?.component).toBe("Bus")
    expect(state?.row).toBe("A")
    expect(state?.["tables:Bus"]).toEqual({ search: "A", offset: 0 })
  })
})
