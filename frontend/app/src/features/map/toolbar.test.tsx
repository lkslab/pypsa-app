/**
 * The map toolbar, wired the way MapView wires it: tab fields for
 * carrier/buses/branches/scale, the map/metrics queries for carriers and
 * has_results, and one combined patch per pick so a preset change is one
 * history entry.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { MapGeoResponse, MapMetricsResponse } from "@/lib/api/client"
import { useMapGeo, useMapMetrics } from "@/lib/api/queries"
import { useSetTabState, useTabField, useTabState } from "@/stores/tab-context"
import { TabProvider } from "@/stores/tab-providers"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import { EMPTY_MAP_GEO, EMPTY_MAP_METRICS, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { resolveMetrics, type BranchMetric, type BusMetric } from "./model"
import { MapToolbar } from "./toolbar"

const NETWORK_ID = "n1"
const KEY = `network:${NETWORK_ID}`

const GEO: MapGeoResponse = {
  ...EMPTY_MAP_GEO,
  carriers: [
    { name: "AC", buses: 2, branches: 1 },
    { name: "gas", buses: 1, branches: 0 },
  ],
}

const SOLVED_METRICS: MapMetricsResponse = {
  ...EMPTY_MAP_METRICS,
  has_results: true,
  buses: {
    bus: ["bus1", "bus2"],
    carrier: ["AC", "gas"],
    installed_capacity: [10, 5],
    optimal_capacity: [12, 6],
    expanded_capacity: [2, 1],
    capex: [100, 50],
  },
  branches: {
    component: ["Line"],
    name: ["line1"],
    carrier: ["AC"],
    nominal_capacity: [50],
    optimal_capacity: [60],
    expanded_capacity: [10],
  },
}

let http: FetchStub
const originalSetTabState = useTabStore.getState().setTabState
let setTabStateCalls: unknown[][] = []

const entryOf = () => {
  const slice = useTabStore.getState().projects.p1
  return slice?.groups[0].entries.find((e) => e.key === KEY)
}

/** Wires MapToolbar the way MapView will. */
function Harness() {
  const [carrier, setCarrier] = useTabField("carrier", "")
  const [busesField] = useTabField("buses", "optimal_capacity")
  const [branchesField] = useTabField("branches", "optimal_capacity")
  const [scaleField] = useTabField("scale", "")
  const [mapState, setMapState] = useTabState("map", { selection: [] as string[] })
  const setTabState = useSetTabState()
  const { data: geo } = useMapGeo(NETWORK_ID, carrier)
  const { data: metrics } = useMapMetrics(NETWORK_ID, carrier)

  const buses = busesField as BusMetric
  const branches = branchesField as BranchMetric
  const scale = Number(scaleField) || 1
  const resolved = resolveMetrics(metrics, buses, branches)

  return (
    <MapToolbar
      carriers={geo?.carriers ?? []}
      carrier={carrier}
      onCarrier={setCarrier}
      buses={buses}
      branches={branches}
      onMetrics={(patch) => setTabState(patch)}
      resolved={resolved}
      hasResults={metrics?.has_results ?? false}
      scale={scale}
      onScale={(s) => setTabState({ scale: String(s) })}
      selectionCount={mapState.selection.length}
      onClearSelection={() => setMapState({ selection: [] })}
    />
  )
}

const setup = (state: Record<string, unknown> = {}) => {
  const entry: TabEntry = { key: KEY, desc: { kind: "network", networkId: NETWORK_ID }, state }
  useTabStore.setState({
    projects: { p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" } },
    activeProjectId: "p1",
    setTabState: (...args: Parameters<typeof originalSetTabState>) => {
      setTabStateCalls.push(args)
      return originalSetTabState(...args)
    },
  })

  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <TabProvider groupId="g1" entry={entry} isFocused>
        <Harness />
      </TabProvider>
    </Wrapper>,
  )
}

beforeEach(() => {
  http = stubFetch()
  setTabStateCalls = []
  useTabStore.setState({ projects: {}, activeProjectId: null })
  http.route(`/api/v1/networks/${NETWORK_ID}/map`, GEO)
  http.route(`/api/v1/networks/${NETWORK_ID}/map/metrics`, EMPTY_MAP_METRICS)
})

describe("MapToolbar", () => {
  it("picking a preset writes buses, branches and preset in one patch", async () => {
    http.route(`/api/v1/networks/${NETWORK_ID}/map/metrics`, SOLVED_METRICS)
    setup()
    await waitFor(() => expect(screen.queryByText(/No results yet/)).not.toBeInTheDocument())

    const combos = screen.getAllByRole("combobox")
    await userEvent.click(combos[1]) // preset
    await userEvent.click(await screen.findByRole("option", { name: /Expansion/ }))

    await waitFor(() => expect(entryOf()?.state.preset).toBe("expansion"))
    expect(entryOf()?.state.buses).toBe("expanded_capacity")
    expect(entryOf()?.state.branches).toBe("expanded_capacity")
    expect(setTabStateCalls).toHaveLength(1)
    expect(setTabStateCalls[0][2]).toEqual({
      preset: "expansion",
      buses: "expanded_capacity",
      branches: "expanded_capacity",
    })
  })

  it("picking Balance writes buses, branches and preset in one patch", async () => {
    http.route(`/api/v1/networks/${NETWORK_ID}/map/metrics`, SOLVED_METRICS)
    setup()
    await waitFor(() => expect(screen.queryByText(/No results yet/)).not.toBeInTheDocument())

    const combos = screen.getAllByRole("combobox")
    await userEvent.click(combos[1]) // preset
    await userEvent.click(await screen.findByRole("option", { name: /Balance/ }))

    await waitFor(() => expect(entryOf()?.state.preset).toBe("balance"))
    expect(entryOf()?.state.buses).toBe("energy_balance")
    expect(entryOf()?.state.branches).toBe("flow")
    expect(setTabStateCalls).toHaveLength(1)
    expect(setTabStateCalls[0][2]).toEqual({
      preset: "balance",
      buses: "energy_balance",
      branches: "flow",
    })
  })

  it("picking a metric clears the preset", async () => {
    http.route(`/api/v1/networks/${NETWORK_ID}/map/metrics`, SOLVED_METRICS)
    setup()
    await waitFor(() => expect(screen.queryByText(/No results yet/)).not.toBeInTheDocument())

    const combos = screen.getAllByRole("combobox")
    await userEvent.click(combos[2]) // bus metric
    await userEvent.click(await screen.findByRole("option", { name: /Capex/ }))

    await waitFor(() => expect(entryOf()?.state.buses).toBe("capex"))
    expect(entryOf()?.state.preset).toBe("")
  })

  it("an unsolved payload locks the results-only options, shows the fallback suffix, and the banner", async () => {
    setup()
    await screen.findByText(/No results yet/)

    expect(screen.getByText("Optimal Capacity (showing installed capacity)")).toBeInTheDocument()

    const combos = screen.getAllByRole("combobox")
    await userEvent.click(combos[1]) // preset
    const expansion = await screen.findByRole("option", { name: /Expansion/ })
    expect(expansion).toHaveAttribute("aria-disabled", "true")

    await userEvent.click(expansion)
    expect(entryOf()?.state.preset).toBeUndefined()
  })

  it("an unsolved payload locks Balance and the two time-varying metric entries", async () => {
    setup()
    await screen.findByText(/No results yet/)

    const combos = screen.getAllByRole("combobox")
    await userEvent.click(combos[1]) // preset
    const balance = await screen.findByRole("option", { name: /Balance/ })
    expect(balance).toHaveAttribute("aria-disabled", "true")
    await userEvent.click(balance)
    expect(entryOf()?.state.preset).toBeUndefined()
    await userEvent.keyboard("{Escape}")

    await userEvent.click(combos[2]) // bus metric
    const energyBalance = await screen.findByRole("option", { name: /Energy Balance/ })
    expect(energyBalance).toHaveAttribute("aria-disabled", "true")
    await userEvent.keyboard("{Escape}")

    await userEvent.click(combos[3]) // branch metric
    const flow = await screen.findByRole("option", { name: /Flow/ })
    expect(flow).toHaveAttribute("aria-disabled", "true")
  })

  it("a solved payload unlocks the options and shows no banner", async () => {
    http.route(`/api/v1/networks/${NETWORK_ID}/map/metrics`, SOLVED_METRICS)
    setup()
    await waitFor(() => expect(screen.queryByText(/No results yet/)).not.toBeInTheDocument())

    const combos = screen.getAllByRole("combobox")
    await userEvent.click(combos[1]) // preset
    const expansion = await screen.findByRole("option", { name: /Expansion/ })
    expect(expansion).not.toHaveAttribute("aria-disabled", "true")
  })

  it("picking a carrier writes the carrier field", async () => {
    setup()

    const combos = screen.getAllByRole("combobox")
    await userEvent.click(combos[0]) // carrier
    await userEvent.click(await screen.findByRole("option", { name: /gas/ }))

    await waitFor(() => expect(entryOf()?.state.carrier).toBe("gas"))
  })

  it("committing the scale slider writes the scale field", async () => {
    setup()

    await userEvent.click(screen.getByRole("button", { name: "Glyph scale" }))
    const slider = await screen.findByRole("slider")
    slider.focus()
    await userEvent.keyboard("{ArrowRight}")

    await waitFor(() => expect(entryOf()?.state.scale).toBe(String(2 ** 0.05)))
  })

  it("shows the x0.25 floor accurately instead of rounding it to x0.3", async () => {
    setup({ scale: String(0.25) })

    await userEvent.click(screen.getByRole("button", { name: "Glyph scale" }))

    expect(await screen.findByText("x0.25")).toBeInTheDocument()
  })

  it("the clear button empties the selection", async () => {
    setup({ map: { selection: ["bus1"] } })

    expect(screen.getByText("1 selected")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Clear selection" }))

    await waitFor(() => {
      const state = entryOf()?.state.map as { selection: string[] } | undefined
      expect(state?.selection).toEqual([])
    })
  })
})
