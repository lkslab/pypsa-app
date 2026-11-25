/** Render test for the explorer, one test per surface. */
import { act, cleanup, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation, useNavigate } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useDialogStore } from "@/stores/dialogs"
import { groupsOf, markUnseen, retain, useTabStore } from "@/workspace"
import { UrlSync } from "@/workspace"
import { useShellStore } from "./store"
import {
  EMPTY_CONTENTS,
  LIST_META,
  NETWORK_ENTRY,
  PROJECT,
  RUN,
  renderApp,
  stubFetch,
  type FetchStub,
  emptyMapBoard,
} from "@/test/query-harness"
import { SidebarExplorer } from "./SidebarExplorer"

const PROJECTS = "/api/v1/projects/"

const projectSummary = (
  id: string,
  name: string,
  effective_role: "owner" | "editor" | "viewer" = "owner",
) => ({
  id,
  name,
  effective_role,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

const projectList = (
  id: string,
  name: string,
  effective_role: "owner" | "editor" | "viewer" = "owner",
) => ({
  data: [projectSummary(id, name, effective_role)],
  meta: { ...LIST_META, total: 1, count: 1 },
})

/** A ready listing entry whose record path is `path`. */
const network = (path: string, name: string, over: Partial<typeof NETWORK_ENTRY> = {}) => ({
  ...NETWORK_ENTRY,
  path,
  name,
  ...over,
})

const NETWORKS = "/api/v1/projects/A/networks"
const routeNetworks = (data: (typeof NETWORK_ENTRY)[]) => fetchStub.route(NETWORKS, { data })

/** A runs-list row of project A. */
const runRow = (
  id: string,
  configfile: string,
  created_at = "2026-01-01T00:00:00Z",
  status: (typeof RUN)["status"] = "COMPLETED",
) => ({ ...RUN, id, project_id: "A", configfile, created_at, status })

let fetchStub: FetchStub

beforeEach(() => {
  // Modality is document-wide state: start each test as if the user last pressed a key.
  document.dispatchEvent(new KeyboardEvent("keydown", { key: "Shift" }))
  fetchStub = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "A" })
  useShellStore.setState({ foldedKinds: [], foldedGroups: {}, pins: {} })
  useDialogStore.setState({ open: null })
  retain([])
  fetchStub.route(PROJECTS, projectList("A", "Alpha"))
  fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha"))
  fetchStub.route("/api/v1/projects/A/contents", EMPTY_CONTENTS)
  fetchStub.route("/api/v1/projects/A/boards/map", emptyMapBoard("A"))
  fetchStub.route(NETWORKS, { data: [] })
})

afterEach(() => {
  vi.useRealTimers()
})

function Probe() {
  const { pathname, search } = useLocation()
  return <div data-testid="path">{`${pathname}${search}`}</div>
}

const path = () => screen.getByTestId("path").textContent

function renderExplorer(initialPath = "/projects/A", expanded = true, runsEnabled = false) {
  useTabStore.setState({ activeProjectId: initialPath.match(/^\/projects\/([^/]+)/)?.[1] ?? null })
  return renderApp(
    <>
      <header>Sidebar header</header>
      <SidebarExplorer expanded={expanded} />
      <Probe />
    </>,
    { route: initialPath, stub: fetchStub, auth: { version: { runs_enabled: runsEnabled } } },
  )
}

/** The explorer with runs enabled and the given runs list for project A. */
function renderWithRuns(runs: ReturnType<typeof runRow>[]) {
  fetchStub.route("/api/v1/runs/", {
    data: runs,
    meta: { ...LIST_META, total: runs.length, count: runs.length },
  })
  return renderExplorer("/projects/A", true, true)
}

/** The title attributes of a category's rows, in DOM order, so a row order can be asserted. */
const titlesInOrder = (titles: string[]): string[] =>
  [...document.querySelectorAll("[title]")]
    .map((el) => el.getAttribute("title") ?? "")
    .filter((t) => titles.includes(t))

describe("SidebarExplorer", () => {
  it("renders a failed list as an error state inside the explorer, the header staying", async () => {
    fetchStub.route(NETWORKS, { detail: "Listing unavailable" }, 500)
    renderExplorer()

    expect(await screen.findByText("Listing unavailable")).toBeInTheDocument()
    expect(screen.getByText("Sidebar header")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument()
  })

  it("renders the headings in order with their counts", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    renderWithRuns([runRow("r1", "config/a.yaml")])

    await screen.findByRole("button", { name: "Runs" }) // runs_enabled arrives with the routed version
    const headings = screen.getAllByRole("button", { name: /^(Networks|Reports|Runs)$/ })
    expect(headings.map((h) => h.textContent)).toEqual(["Reports", "Networks", "Runs"])
    await screen.findByText("Net two")
    expect(screen.getByRole("button", { name: "Networks" }).parentElement).toHaveTextContent(
      "Networks2",
    )
    expect(screen.getByRole("button", { name: "Runs" }).parentElement).toHaveTextContent("Runs1")
  })

  it("hides a category's rows on a fold click without navigating", async () => {
    routeNetworks([network("n1", "Base case")])
    renderExplorer()

    await screen.findByText("Base case")
    await userEvent.click(screen.getByRole("button", { name: "Networks" }))

    expect(screen.queryByText("Base case")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Networks" })).toHaveAttribute(
      "aria-expanded",
      "false",
    )
    expect(path()).toBe("/projects/A")
  })

  it("shows a New results dot on the row of a tab with an unseen section", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "network:n1",
                  desc: { kind: "network", path: "n1", projectId: "A" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "network:n1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    markUnseen("network:n1", "results")
    renderExplorer()

    await screen.findByText("Net one")
    const row = screen.getByRole("button", { name: /net one/i })
    expect(within(row).getByRole("status")).toHaveTextContent("New results")
    const other = screen.getByRole("button", { name: /net two/i })
    expect(within(other).queryByRole("status")).toBeNull()
  })

  it("shows a New inputs dot on a run row with unseen inputs", async () => {
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "run:r1",
                  desc: { kind: "run", runId: "r1", projectId: "A" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "run:r1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    markUnseen("run:r1", "inputs")
    routeNetworks([])
    renderWithRuns([runRow("r1", "config/one.yaml")])

    const row = await screen.findByRole("button", { name: /one\.yaml/i })
    expect(within(row).getByRole("status")).toHaveTextContent("New inputs")
  })

  it("shows a New comparisons dot on a run row with unseen comparisons", async () => {
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "run:r1",
                  desc: { kind: "run", runId: "r1", projectId: "A" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "run:r1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    markUnseen("run:r1", "compare")
    routeNetworks([])
    renderWithRuns([runRow("r1", "config/one.yaml")])

    const row = await screen.findByRole("button", { name: /one\.yaml/i })
    expect(within(row).getByRole("status")).toHaveTextContent("New comparisons")
  })

  it("opens a row as a tab, and only the focused group's row carries aria-current", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    renderExplorer()

    await userEvent.click(await screen.findByText("Net one"))
    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(screen.getByRole("button", { name: /net one/i })).toHaveAttribute("aria-current", "true")
    expect(screen.getByRole("button", { name: /net two/i })).not.toHaveAttribute("aria-current")

    cleanup()
    const entry = (path: string) => ({
      key: `network:${path}`,
      desc: { kind: "network" as const, path, projectId: "A" },
      state: { fields: {}, scratch: {} },
    })
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            { id: "g1", entries: [entry("n1")], activeKey: "network:n1" },
            { id: "g2", entries: [entry("n2")], activeKey: "network:n2" },
          ],
          focusedGroupId: "g2",
        },
      },
      activeProjectId: "A",
    })
    renderExplorer()
    expect(await screen.findByRole("button", { name: /net one/i })).not.toHaveAttribute(
      "aria-current",
    )
    expect(screen.getByRole("button", { name: /net two/i })).toHaveAttribute("aria-current", "true")
  })

  it("raises the delete request from the row menu and from right-click", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "owner"))
    routeNetworks([network("n1", "Base case", { origin: "upload" })])
    renderExplorer()

    const row = await screen.findByRole("button", { name: /base case/i })
    await userEvent.click(await within(row).findByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    const request = { kind: "delete-network", projectId: "A", path: "n1", label: "Base case" }
    expect(useDialogStore.getState().open).toEqual(request)
    expect(groupsOf(useTabStore.getState())[0]?.entries ?? []).toEqual([])

    useDialogStore.setState({ open: null })
    await userEvent.keyboard("{Escape}")
    await userEvent.pointer({ keys: "[MouseRight]", target: row })
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    expect(useDialogStore.getState().open).toEqual(request)
  })

  it("raises the upload request from the Networks action", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    renderExplorer()

    await userEvent.click(await screen.findByRole("button", { name: "Upload network" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "upload-network", projectId: "A" })
  })

  // createProjectReport invalidates on the client SidebarExplorer hands it, the one renderApp mounts.
  it("creates a report from the Reports action and opens it as a tab", async () => {
    // Starting with no active project lets UrlSync create the slice, as landing on a project does.
    useTabStore.setState({ projects: {}, activeProjectId: null })
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    fetchStub.route(
      "/api/v1/reports/",
      {
        id: "r1",
        name: "New report",
        markdown: "",
        project_id: "A",
        effective_role: "editor",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )
    renderApp(
      <Routes>
        <Route
          path="projects/:projectId/*"
          element={
            <>
              <SidebarExplorer expanded />
              <UrlSync />
            </>
          }
        />
      </Routes>,
      { route: "/projects/A", stub: fetchStub },
    )

    await userEvent.click(await screen.findByRole("button", { name: "New report" }))

    await waitFor(() =>
      expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["report:r1"]),
    )
  })

  it("moves a pinned row above the separator and keeps the pin across a rehydrate", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two"), network("n3", "Net three")])
    renderExplorer()
    await screen.findByText("Net one")
    expect(screen.queryByRole("separator")).not.toBeInTheDocument()

    await userEvent.click(
      within(screen.getByTitle("Net three")).getByRole("button", { name: "Pin" }),
    )

    expect(titlesInOrder(["Net one", "Net two", "Net three"])).toEqual([
      "Net three",
      "Net one",
      "Net two",
    ])
    expect(screen.getAllByRole("separator")).toHaveLength(1)

    const persisted = localStorage.getItem("pypsa-sidebar")!
    useShellStore.setState({ pins: {} })
    localStorage.setItem("pypsa-sidebar", persisted)
    await act(() => useShellStore.persist.rehydrate())
    expect(titlesInOrder(["Net one", "Net two", "Net three"])[0]).toBe("Net three")
  })

  it("fills a hovered run's network and fades the others", async () => {
    routeNetworks([
      network("n1", "Net one", { run_id: "r1" }),
      network("n2", "Net two", { run_id: null }),
    ])
    renderWithRuns([runRow("r1", "config/one.yaml")])
    await screen.findByText("Net one")
    await screen.findByTitle(/one.yaml/)

    await userEvent.hover(screen.getByTitle(/one.yaml/))

    expect(screen.getByTitle("Net one")).toHaveAttribute("data-link", "fill")
    expect(screen.getByTitle("Net two")).toHaveAttribute("data-link", "fade")
  })

  it("renders nothing collapsed or off a project route", async () => {
    routeNetworks([network("n1", "Base case")])
    const { container } = renderExplorer("/projects/A", false)
    await waitFor(() => expect(container.querySelector("[role='group']")).toBeNull())
    cleanup()

    const off = renderExplorer("/")
    await waitFor(() => expect(off.container.querySelector("[role='group']")).toBeNull())
  })

  it("shows none of the previous project's runs after a project switch", async () => {
    fetchStub.route("/api/v1/projects/B/contents", EMPTY_CONTENTS)
    fetchStub.route("/api/v1/projects/B/boards/map", emptyMapBoard("B"))
    fetchStub.route("/api/v1/projects/B/networks", { data: [] })
    fetchStub.route("/api/v1/projects/B", { ...PROJECT, id: "B", name: "Beta" })
    fetchStub.route("/api/v1/runs/", {
      data: [runRow("r1", "config/a.yaml")],
      meta: { ...LIST_META, total: 1, count: 1 },
    })
    // B's runs never answer, so only a placeholder could fill its list.
    const stubbed = globalThis.fetch
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.url
      const filter = new URL(url, "http://x").searchParams.get("filter_q") ?? ""
      return filter.includes('"B"') ? new Promise(() => {}) : stubbed(input, init)
    })
    function Switch() {
      const navigate = useNavigate()
      return (
        <button
          type="button"
          onClick={() => {
            useTabStore.setState({ activeProjectId: "B" })
            navigate("/projects/B")
          }}
        >
          go
        </button>
      )
    }
    renderApp(
      <>
        <SidebarExplorer expanded />
        <Switch />
      </>,
      { route: "/projects/A", stub: fetchStub, auth: { version: { runs_enabled: true } } },
    )
    await screen.findByText("a.yaml")

    await userEvent.click(screen.getByRole("button", { name: "go" }))

    await waitFor(() => expect(screen.queryByText("a.yaml")).not.toBeInTheDocument())
  })

  describe("run groups", () => {
    const RUN_NETWORKS = [
      network("results/networks/a.nc", "Net a", { run_id: "r1" }),
      network("results/networks/b.nc", "Net b", { run_id: "r2" }),
    ]
    /** The group header button of a run, not its row in the Runs category. */
    const header = (label: RegExp) =>
      screen.getAllByRole("button", { name: label }).find((b) => b.hasAttribute("aria-expanded"))!

    /** Waits for the runs list: until it lands the groups are not built from it. */
    const headerReady = (label: RegExp) => waitFor(() => expect(header(label)).toBeInTheDocument())

    it("folds and unfolds a run group on a header click, and keeps it across a rehydrate", async () => {
      routeNetworks(RUN_NETWORKS)
      renderWithRuns([runRow("r1", "config/one.yaml"), runRow("r2", "config/two.yaml")])
      await headerReady(/one.yaml/)
      await screen.findByText("Net a")
      // The newest run's group is open, the older one folded.
      expect(screen.queryByText("Net b")).not.toBeInTheDocument()

      await userEvent.click(header(/two.yaml/))
      expect(screen.getByText("Net b")).toBeInTheDocument()
      await userEvent.click(header(/one.yaml/))
      expect(screen.queryByText("Net a")).not.toBeInTheDocument()
      expect(header(/one.yaml/)).toHaveAttribute("aria-expanded", "false")

      const persisted = localStorage.getItem("pypsa-sidebar")!
      useShellStore.setState({ foldedGroups: {} })
      localStorage.setItem("pypsa-sidebar", persisted)
      await act(() => useShellStore.persist.rehydrate())
      expect(screen.queryByText("Net a")).not.toBeInTheDocument()
      expect(screen.getByText("Net b")).toBeInTheDocument()
    })

    it("expands the more row on click", async () => {
      routeNetworks([
        network("results/networks/a.nc", "Net a", { run_id: "r1" }),
        network("resources/networks/m1.nc", "Mid one", { run_id: "r1" }),
        network("resources/networks/m2.nc", "Mid two", { run_id: "r1" }),
      ])
      renderWithRuns([runRow("r1", "config/one.yaml")])
      await headerReady(/one.yaml/)
      await screen.findByText("Net a")
      expect(screen.queryByText("Mid one")).not.toBeInTheDocument()

      await userEvent.click(screen.getByRole("button", { name: "2 more" }))

      expect(screen.getByText("Mid one")).toBeInTheDocument()
      expect(screen.getByText("Mid two")).toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "2 more" })).not.toBeInTheDocument()
    })

    it("opens the run tab from the header's context menu", async () => {
      routeNetworks(RUN_NETWORKS)
      renderWithRuns([runRow("r1", "config/one.yaml"), runRow("r2", "config/two.yaml")])
      await headerReady(/one.yaml/)
      await screen.findByText("Net a")

      await userEvent.pointer({ keys: "[MouseRight]", target: header(/one.yaml/) })
      await userEvent.click(await screen.findByRole("menuitem", { name: "Open run" }))

      await waitFor(() =>
        expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["run:r1"]),
      )
    })

    it("renders no network rows before the runs list resolves", async () => {
      routeNetworks(RUN_NETWORKS)
      const stubbed = globalThis.fetch
      vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.url
        return url.includes("/api/v1/runs/") ? new Promise(() => {}) : stubbed(input, init)
      })
      renderExplorer("/projects/A", true, true)
      await screen.findByRole("button", { name: "Networks" })
      // Let the networks listing land; only the runs list stays pending.
      await act(() => new Promise((r) => setTimeout(r, 50)))

      expect(screen.queryByText("Net a")).not.toBeInTheDocument()
    })
  })
})
