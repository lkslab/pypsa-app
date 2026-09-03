/**
 * The shared Map/Tables lens for a network tab. What is pinned here is that the
 * toggle and the body agree on the "view" tab field, that a click writes it
 * through, that a seeded view lands on the right lens, and that the palette
 * commands sharing the field are offered only against a focused network.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { TabProvider } from "@/stores/tab-context"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import { commands } from "@/components/palette/commands"
import { NetworkLensBody, NetworkLensToggle } from "./NetworkLens"

const NETWORK_ID = "n1"
const KEY = `network:${NETWORK_ID}`

vi.mock("@/features/tables/TablesView", () => ({
  default: ({ networkId }: { networkId: string }) => <div data-testid="tables-view">tables:{networkId}</div>,
}))

// MapView is its own untested seam (real maplibre/deck.gl, no unit coverage
// per the map lens plan); what belongs to this file is the toggle/body wiring.
vi.mock("@/features/map/MapView", () => ({
  default: ({ networkId }: { networkId: string }) => <div data-testid="map-view">map:{networkId}</div>,
}))

const entryOf = () => {
  const slice = useTabStore.getState().projects.p1
  return slice?.groups[0].entries.find((e) => e.key === KEY)
}

/** Reads the live tab entry from the store, so a view write re-renders both pieces. */
function Harness() {
  const entry = useTabStore((s) => s.projects.p1?.groups[0].entries.find((e) => e.key === KEY))
  if (!entry) return null
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <NetworkLensToggle />
      <NetworkLensBody networkId={NETWORK_ID} />
    </TabProvider>
  )
}

const setup = (state: Record<string, unknown> = {}) => {
  const entry: TabEntry = { key: KEY, desc: { kind: "network", networkId: NETWORK_ID }, state }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: { p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" } },
  })

  render(
    <MemoryRouter>
      <Harness />
    </MemoryRouter>,
  )
}

beforeEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

describe("NetworkLensToggle and NetworkLensBody", () => {
  it("renders the Map and Tables options, defaulting to the map lens", async () => {
    setup()
    expect(screen.getByRole("button", { name: "Map" })).toHaveAttribute("data-pressed")
    expect(screen.getByRole("button", { name: "Tables" })).not.toHaveAttribute("data-pressed")
    expect(await screen.findByTestId("map-view")).toHaveTextContent(`map:${NETWORK_ID}`)
    expect(screen.queryByTestId("tables-view")).not.toBeInTheDocument()
  })

  it("writes view=tables into the tab state and renders TablesView on click", async () => {
    setup()
    await userEvent.click(screen.getByRole("button", { name: "Tables" }))

    await waitFor(() => expect(entryOf()?.state.view).toBe("tables"))
    expect(await screen.findByTestId("tables-view")).toHaveTextContent(`tables:${NETWORK_ID}`)
    expect(screen.getByRole("button", { name: "Tables" })).toHaveAttribute("data-pressed")
  })

  it("selects Tables on mount when the tab arrives with view already set", async () => {
    setup({ view: "tables" })
    expect(await screen.findByTestId("tables-view")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Tables" })).toHaveAttribute("data-pressed")
  })

  it("resolves an unrecognized view value to the map lens rather than crashing", () => {
    setup({ view: "bogus" })
    expect(screen.getByTestId("map-view")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Map" })).toHaveAttribute("data-pressed")
  })
})

describe("view.map and view.tables commands", () => {
  const mapCmd = commands.find((c) => c.id === "view.map")!
  const tablesCmd = commands.find((c) => c.id === "view.tables")!
  const navigate = () => {}

  it("are hidden with no focused network", () => {
    expect(mapCmd.enabled?.({ navigate })).toBe(false)
    expect(tablesCmd.enabled?.({ navigate })).toBe(false)
  })

  it("are offered once a network tab is focused", () => {
    expect(mapCmd.enabled?.({ networkId: NETWORK_ID, navigate })).toBe(true)
    expect(tablesCmd.enabled?.({ networkId: NETWORK_ID, navigate })).toBe(true)
  })

  it("write their view into the focused tab", () => {
    setup()
    tablesCmd.run({ networkId: NETWORK_ID, navigate })
    expect(entryOf()?.state.view).toBe("tables")

    mapCmd.run({ networkId: NETWORK_ID, navigate })
    expect(entryOf()?.state.view).toBe("map")
  })
})
