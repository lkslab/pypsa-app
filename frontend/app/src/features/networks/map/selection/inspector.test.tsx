/**
 * The map's inspector panel: one bus, one branch, or a multi-location set.
 * Plain render tests for the three targets, plus one harness-backed test for
 * the "Show in tables" tab-store patch (the shape MapView wires it to) and one
 * for the panel's absence from its parent's conditional composition.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { TabProvider } from "@/workspace"
import { useTabEntry } from "@/workspace"
import { useTabStore, type TabEntry } from "@/workspace"
import type { MapGeoResponse, SourceValuesResponse } from "@/lib/api/types"
import { valuesBusTable } from "../data/tables"
import { MapInspector } from "./inspector"
import type { InspectorTarget } from "./selection"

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
    length: Array(7).fill(100),
    geometry: Array(7).fill(null),
  },
}

const busValues: SourceValuesResponse = {
  unit: "MW",
  signed: true,
  time_varying: false,
  members: ["A", "A", "B"],
  component: null,
  carrier: ["wind", "gas", "wind"],
  steps: null,
  values: [[120, 40, 90]],
}

const colorFor = (c: string) => `color-${c}`
const nameFor = (c: string) => c.toUpperCase()

const baseProps = {
  geo,
  busTable: valuesBusTable(busValues, 0, "AC"),
  branchVals: null,
  branchLabel: null,
  branchUnit: "",
  branchColorVals: null,
  branchColorLabel: null,
  branchColorUnit: "",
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
    render(
      <MapInspector
        {...baseProps}
        target={{ kind: "bus", index: 0 }}
        onClose={() => (closed = true)}
      />,
    )
    await userEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(closed).toBe(true)
  })
})

describe("MapInspector branch target", () => {
  it("renders the route rows, and its action carries the edge's component", async () => {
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

    await userEvent.click(screen.getByRole("button", { name: "Show in tables" }))
    expect(called).toEqual(["Line", "L1"])
  })

  it("renders one row per active branch channel, each with its own label and unit", () => {
    render(
      <MapInspector
        {...baseProps}
        branchVals={Array(7).fill(150)}
        branchLabel="Installed capacity"
        branchUnit="MW"
        branchColorVals={Array(7).fill(0.5)}
        branchColorLabel="Capital cost"
        branchColorUnit="km"
        target={{ kind: "branch", index: 0 }}
      />,
    )
    expect(screen.getByText("Installed capacity")).toBeInTheDocument()
    expect(screen.getByText("150 MW")).toBeInTheDocument()
    expect(screen.getByText("Capital cost")).toBeInTheDocument()
    expect(screen.getByText("0.5 km")).toBeInTheDocument()
  })

  it("omits the channel rows when the width and colour channels are off", () => {
    render(<MapInspector {...baseProps} target={{ kind: "branch", index: 0 }} />)
    expect(screen.queryByText("Installed capacity")).not.toBeInTheDocument()
    expect(screen.queryByText("Capital cost")).not.toBeInTheDocument()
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
    render(
      <MapInspector
        {...baseProps}
        busTable={splitBusTable}
        split={true}
        target={{ kind: "bus", index: 0 }}
      />,
    )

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
    const { setFields, setScratch } = useTabEntry()
    const onShowInTables = (component: string, row: string) => {
      setFields({ section: "tables", component, row })
      setScratch("tables", { [component]: { search: row, offset: 0 } })
    }
    return <MapInspector {...baseProps} target={target} onShowInTables={onShowInTables} />
  }

  it("switches the section to tables, selects the row and seeds the table's search", async () => {
    const entry: TabEntry = {
      key: KEY,
      desc: { kind: "network", path: "n1", projectId: "p1" },
      state: { fields: {}, scratch: {} },
    }
    useTabStore.setState({
      projects: {
        p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" },
      },
      activeProjectId: "p1",
    })

    render(
      <TabProvider groupId="g1" entry={entry} isFocused>
        <ShowInTablesHarness target={{ kind: "bus", index: 0 }} />
      </TabProvider>,
    )

    await userEvent.click(screen.getByRole("button", { name: "Show in tables" }))

    const state = useTabStore.getState().projects.p1?.groups[0].entries[0].state
    expect(state?.fields.section).toBe("tables")
    expect(state?.fields.component).toBe("Bus")
    expect(state?.fields.row).toBe("A")
    expect(state?.scratch.tables).toEqual({ Bus: { search: "A", offset: 0 } })
  })
})
