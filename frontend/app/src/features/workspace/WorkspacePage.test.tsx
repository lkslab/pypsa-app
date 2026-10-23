/**
 * WorkspacePage wired to TabPage and NETWORK_KIND. What is pinned here is that
 * the section bar defaults to Map, a click or a seeded tab state lands on the
 * right section, an unknown value falls back to Map, there is no header bar
 * naming the network, and the palette commands that write "section" are gated
 * on a focused network tab.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { TabProvider } from "@/stores/tab-providers"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import { commands } from "@/components/palette/commands"
import { NETWORK_ENTRY, stubFetch, testQueryClient } from "@/test/query-harness"
import WorkspacePage from "./WorkspacePage"

const NETWORK_ID = "n1"
const KEY = `network:${NETWORK_ID}`

vi.mock("@/features/tables/TablesView", () => ({
  default: ({ path }: { path: string }) => <div data-testid="tables-view">tables:{path}</div>,
}))

vi.mock("@/features/networks/results/ResultsView", () => ({
  default: ({ path }: { path: string }) => <div data-testid="results-view">results:{path}</div>,
}))

// MapView uses real maplibre/deck.gl and is untested on its own, this file
// only covers the frame's wiring.
vi.mock("@/features/map/MapView", () => ({
  default: ({ path }: { path: string }) => <div data-testid="map-view">map:{path}</div>,
}))

const entryOf = () => {
  const slice = useTabStore.getState().projects.p1
  return slice?.groups[0].entries.find((e) => e.key === KEY)
}

/** Reads the live tab entry from the store, so a section write re-renders the page. */
function Harness() {
  const entry = useTabStore((s) => s.projects.p1?.groups[0].entries.find((e) => e.key === KEY))
  if (!entry) return null
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <WorkspacePage />
    </TabProvider>
  )
}

const setup = (state: Record<string, unknown> = {}) => {
  const entry: TabEntry = { key: KEY, desc: { kind: "network", path: NETWORK_ID }, state }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: { p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" } },
  })

  const client = testQueryClient()
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <Harness />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
  stubFetch()
})

describe("WorkspacePage", () => {
  it("lists Map, Tables and Results in the section bar, Map selected by default", async () => {
    setup()
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Map", "Tables", "Results"])
    expect(screen.getByRole("tab", { name: "Map" })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "false")
    expect(screen.getByRole("tab", { name: "Results" })).toHaveAttribute("aria-selected", "false")
    expect(await screen.findByTestId("map-view")).toHaveTextContent(`map:${NETWORK_ID}`)
    expect(screen.queryByTestId("tables-view")).not.toBeInTheDocument()
    expect(screen.queryByTestId("results-view")).not.toBeInTheDocument()
  })

  it("writes section: results into the tab state and renders ResultsView on click", async () => {
    setup()
    await userEvent.click(screen.getByRole("tab", { name: "Results" }))

    await waitFor(() => expect(entryOf()?.state.section).toBe("results"))
    expect(await screen.findByTestId("results-view")).toHaveTextContent(`results:${NETWORK_ID}`)
    expect(screen.getByRole("tab", { name: "Results" })).toHaveAttribute("aria-selected", "true")
  })

  it("selects Results on mount when the tab arrives with section=results", async () => {
    setup({ section: "results" })
    expect(await screen.findByTestId("results-view")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Results" })).toHaveAttribute("aria-selected", "true")
  })

  it("writes section: tables into the tab state and renders TablesView on click", async () => {
    setup()
    await userEvent.click(screen.getByRole("tab", { name: "Tables" }))

    await waitFor(() => expect(entryOf()?.state.section).toBe("tables"))
    expect(await screen.findByTestId("tables-view")).toHaveTextContent(`tables:${NETWORK_ID}`)
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "true")
  })

  it("selects Tables on mount when the tab arrives with section already set", async () => {
    setup({ section: "tables" })
    expect(await screen.findByTestId("tables-view")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "true")
  })

  it("resolves an unrecognized section value to the map", () => {
    setup({ section: "bogus" })
    expect(screen.getByTestId("map-view")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Map" })).toHaveAttribute("aria-selected", "true")
  })

  it("does not render a header bar naming the network", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p1/networks/detail", {
      ...NETWORK_ENTRY,
      path: NETWORK_ID,
      name: "My Network",
      effective_role: "owner",
    })
    http.route("/api/v1/projects/p1/networks", { data: [{ ...NETWORK_ENTRY, path: NETWORK_ID, name: "My Network" }] })
    setup()
    await screen.findByTestId("map-view")
    expect(screen.queryByText("My Network")).not.toBeInTheDocument()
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
    expect(mapCmd.enabled?.({ networkPath: NETWORK_ID, navigate })).toBe(true)
    expect(tablesCmd.enabled?.({ networkPath: NETWORK_ID, navigate })).toBe(true)
  })

  it("write their section into the focused tab", () => {
    setup()
    tablesCmd.run({ networkPath: NETWORK_ID, navigate })
    expect(entryOf()?.state.section).toBe("tables")

    mapCmd.run({ networkPath: NETWORK_ID, navigate })
    expect(entryOf()?.state.section).toBe("map")
  })
})
