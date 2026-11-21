/** NetworkTab wired to TabPage and NETWORK_KIND: section bar, fallback to Results, palette gating. */
import type { ReactNode } from "react"
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { QueryBoundary } from "@/components/QueryBoundary"
import { TabProvider } from "@/workspace"
import { useTabStore, type TabEntry } from "@/workspace"
import { commands } from "@/shell/commands"
import { NETWORK_ENTRY, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import NetworkTab from "./NetworkTab"

const NETWORK_ID = "n1"
const KEY = `network:${NETWORK_ID}`

vi.mock("@/features/boards", () => ({
  BoardView: ({
    scopeId,
    renderExtra,
  }: {
    scopeId: string
    renderExtra: (figure: { gist: string | null }, payload: { directive: string }) => ReactNode
  }) => (
    <div data-testid="board-view">
      board:{scopeId}
      {renderExtra({ gist: "What is built" }, { directive: '::chart{source="statistics"}' })}
    </div>
  ),
}))

vi.mock("@/features/assistant", () => ({
  AddToReportMenu: ({ projectId, block }: { projectId: string; block: string }) => (
    <div data-testid="add-to-report" data-project={projectId}>
      {block}
    </div>
  ),
  requestChatMessage: () => {},
}))

vi.mock("@/features/networks/tables/TablesView", () => ({
  default: ({ path }: { path: string }) => <div data-testid="tables-view">tables:{path}</div>,
}))

// MapView uses real maplibre/deck.gl and is untested on its own, this file
// only covers the frame's wiring.
vi.mock("@/features/networks/map/MapView", () => ({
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
      <QueryBoundary>
        <NetworkTab />
      </QueryBoundary>
    </TabProvider>
  )
}

const setup = (fields: TabEntry["state"]["fields"] = {}) => {
  const entry: TabEntry = {
    key: KEY,
    desc: { kind: "network", path: NETWORK_ID, projectId: "p1" },
    state: { fields, scratch: {} },
  }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" },
    },
  })

  renderApp(<Harness />, { stub: http })
}

let http: FetchStub

beforeEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
  http = stubFetch()
  http.route("/api/v1/projects/p1/networks/detail", {
    ...NETWORK_ENTRY,
    path: NETWORK_ID,
    effective_role: "owner",
  })
  http.route("/api/v1/projects/p1/networks", { data: [{ ...NETWORK_ENTRY, path: NETWORK_ID }] })
})

describe("NetworkTab", () => {
  it("lists Results, Map and Tables in the section bar, Results selected by default", async () => {
    setup()
    expect(await screen.findByRole("tab", { name: "Results" })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(screen.getByRole("tab", { name: "Map" })).toHaveAttribute("aria-selected", "false")
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "false")
    expect(await screen.findByTestId("board-view")).toHaveTextContent(`board:${NETWORK_ID}`)
    expect(screen.queryByTestId("map-view")).not.toBeInTheDocument()
  })

  it("hands the Results menu the project and the directive with the gist as caption", async () => {
    setup()
    const menu = await screen.findByTestId("add-to-report")
    expect(menu).toHaveAttribute("data-project", "p1")
    expect(menu).toHaveTextContent('::chart{source="statistics" caption="What is built"}')
  })

  it("renders the map when the tab arrives with section map", async () => {
    setup({ section: "map" })
    expect(await screen.findByTestId("map-view")).toHaveTextContent(`map:${NETWORK_ID}`)
    expect(screen.getByRole("tab", { name: "Map" })).toHaveAttribute("aria-selected", "true")
  })

  it("writes section: tables into the tab state and renders TablesView on click", async () => {
    setup()
    await userEvent.click(await screen.findByRole("tab", { name: "Tables" }))

    await waitFor(() => expect(entryOf()?.state.fields.section).toBe("tables"))
    expect(await screen.findByTestId("tables-view")).toHaveTextContent(`tables:${NETWORK_ID}`)
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "true")
  })

  it("selects Tables on mount when the tab arrives with section already set", async () => {
    setup({ section: "tables" })
    expect(await screen.findByTestId("tables-view")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "true")
  })

  it("resolves an unrecognized section value to the results", async () => {
    setup({ section: "bogus" })
    expect(await screen.findByTestId("board-view")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Results" })).toHaveAttribute("aria-selected", "true")
  })

  it("renders the boundary's error with the server's detail when the network read fails", async () => {
    http.route("/api/v1/projects/p1/networks/detail", { detail: "Store offline" }, 500)
    setup()
    expect(await screen.findByText(/store offline/i)).toBeInTheDocument()
    expect(screen.queryByTestId("board-view")).not.toBeInTheDocument()
  })

  it("does not render a header bar naming the network", async () => {
    http.route("/api/v1/projects/p1/networks/detail", {
      ...NETWORK_ENTRY,
      path: NETWORK_ID,
      name: "My Network",
      effective_role: "owner",
    })
    http.route("/api/v1/projects/p1/networks", {
      data: [{ ...NETWORK_ENTRY, path: NETWORK_ID, name: "My Network" }],
    })
    setup()
    await screen.findByTestId("board-view")
    expect(screen.queryByText("My Network")).not.toBeInTheDocument()
  })
})

describe("view.map and view.tables commands", () => {
  const mapCmd = commands.find((c) => c.id === "view.map")!
  const tablesCmd = commands.find((c) => c.id === "view.tables")!
  const navigate = () => {}
  const toggleSidebar = () => {}
  const selectSession = () => {}
  const queryClient = new QueryClient()

  it("are hidden with no focused network", () => {
    expect(mapCmd.enabled?.({ navigate, toggleSidebar, selectSession, queryClient })).toBe(false)
    expect(tablesCmd.enabled?.({ navigate, toggleSidebar, selectSession, queryClient })).toBe(false)
  })

  it("are offered once a network tab is focused", () => {
    expect(
      mapCmd.enabled?.({
        networkPath: NETWORK_ID,
        navigate,
        toggleSidebar,
        selectSession,
        queryClient,
      }),
    ).toBe(true)
    expect(
      tablesCmd.enabled?.({
        networkPath: NETWORK_ID,
        navigate,
        toggleSidebar,
        selectSession,
        queryClient,
      }),
    ).toBe(true)
  })

  it("write their section into the focused tab", () => {
    setup()
    tablesCmd.run({ networkPath: NETWORK_ID, navigate, toggleSidebar, selectSession, queryClient })
    expect(entryOf()?.state.fields.section).toBe("tables")

    mapCmd.run({ networkPath: NETWORK_ID, navigate, toggleSidebar, selectSession, queryClient })
    expect(entryOf()?.state.fields.section).toBe("map")
  })
})
