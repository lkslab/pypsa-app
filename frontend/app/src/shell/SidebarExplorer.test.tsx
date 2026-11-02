/** Render test for the explorer, one test per surface. */
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { queryClient } from "@/lib/api/query-client"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"
import { groupsOf, useTabStore } from "@/workspace"
import { UrlSync } from "@/workspace"
import { useShellStore } from "./store"
import { EMPTY_CONTENTS, LIST_META, NETWORK_ENTRY, RUN, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { AppDialogs } from "./AppDialogs"
import { SidebarExplorer } from "./SidebarExplorer"

const PROJECTS = "/api/v1/projects/"

const projectSummary = (id: string, name: string, effective_role: "owner" | "editor" | "viewer" = "owner") => ({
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

const projectList = (id: string, name: string, effective_role: "owner" | "editor" | "viewer" = "owner") => ({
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

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unconfigured",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  canConfigureModels: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

let fetchStub: FetchStub

beforeEach(() => {
  // Modality is document-wide state: start each test as if the user last pressed a key.
  document.dispatchEvent(new KeyboardEvent("keydown", { key: "Shift" }))
  fetchStub = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "A" })
  useShellStore.setState({ foldedKinds: [], pins: {} })
  useDialogStore.setState({ open: null })
  fetchStub.route(PROJECTS, projectList("A", "Alpha"))
  fetchStub.route("/api/v1/projects/A/contents", EMPTY_CONTENTS)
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
  return render(
    <AuthContext.Provider value={{ ...AUTH, runsEnabled }}>
      <MemoryRouter initialEntries={[initialPath]}>
        <QueryClientProvider client={testQueryClient()}>
          <SidebarExplorer expanded={expanded} />
          <Probe />
        </QueryClientProvider>
      </MemoryRouter>
    </AuthContext.Provider>,
  )
}

/** The explorer with runs enabled and the given runs list for project A. */
function renderWithRuns(runs: ReturnType<typeof runRow>[]) {
  fetchStub.route("/api/v1/runs/", { data: runs, meta: { ...LIST_META, total: runs.length, count: runs.length } })
  return renderExplorer("/projects/A", true, true)
}

/** The title attributes of a category's rows, in DOM order, so a row order can be asserted. */
const titlesInOrder = (titles: string[]): string[] =>
  [...document.querySelectorAll("[title]")]
    .map((el) => el.getAttribute("title") ?? "")
    .filter((t) => titles.includes(t))

describe("SidebarExplorer", () => {
  it("renders the headings in order with their counts", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    renderWithRuns([runRow("r1", "config/a.yaml")])

    const headings = await screen.findAllByRole("button", { name: /^(Networks|Reports|Runs)$/ })
    expect(headings.map((h) => h.textContent)).toEqual(["Reports", "Networks", "Runs"])
    await screen.findByText("Net two")
    expect(screen.getByRole("button", { name: "Networks" }).parentElement).toHaveTextContent("Networks2")
    expect(screen.getByRole("button", { name: "Runs" }).parentElement).toHaveTextContent("Runs1")
  })

  it("hides a category's rows on a fold click without navigating", async () => {
    routeNetworks([network("n1", "Base case")])
    renderExplorer()

    await screen.findByText("Base case")
    await userEvent.click(screen.getByRole("button", { name: "Networks" }))

    expect(screen.queryByText("Base case")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Networks" })).toHaveAttribute("aria-expanded", "false")
    expect(path()).toBe("/projects/A")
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
    expect(await screen.findByRole("button", { name: /net one/i })).not.toHaveAttribute("aria-current")
    expect(screen.getByRole("button", { name: /net two/i })).toHaveAttribute("aria-current", "true")
  })

  it("raises the delete request from the row menu and from right-click", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "owner"))
    routeNetworks([network("n1", "Base case", { origin: "upload" })])
    renderExplorer()

    const row = await screen.findByRole("button", { name: /base case/i })
    await userEvent.click(await within(row).findByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    const request = { kind: "deleteNetwork", projectId: "A", path: "n1", label: "Base case" }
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

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: "A" })
  })

  // createProjectReport invalidates through the singleton query client, so this test mounts against it.
  it("creates a report from the Reports action and opens it as a tab", async () => {
    queryClient.clear()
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
    render(
      <MemoryRouter initialEntries={["/projects/A"]}>
        <QueryClientProvider client={queryClient}>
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
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await userEvent.click(await screen.findByRole("button", { name: "New report" }))

    await waitFor(() => expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["report:r1"]))
    queryClient.clear()
  })

  it("moves a pinned row above the separator and keeps the pin across a rehydrate", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two"), network("n3", "Net three")])
    renderExplorer()
    await screen.findByText("Net one")
    expect(screen.queryByRole("separator")).not.toBeInTheDocument()

    await userEvent.click(within(screen.getByTitle("Net three")).getByRole("button", { name: "Pin" }))

    expect(titlesInOrder(["Net one", "Net two", "Net three"])).toEqual(["Net three", "Net one", "Net two"])
    expect(screen.getAllByRole("separator")).toHaveLength(1)

    const persisted = localStorage.getItem("pypsa-sidebar")!
    useShellStore.setState({ pins: {} })
    localStorage.setItem("pypsa-sidebar", persisted)
    await act(() => useShellStore.persist.rehydrate())
    expect(titlesInOrder(["Net one", "Net two", "Net three"])[0]).toBe("Net three")
  })

  it("drops a deleted network's pin from storage once the confirm resolves", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "owner"))
    routeNetworks([network("n1", "Base case", { origin: "upload" })])
    useShellStore.getState().togglePin("A", "network", "n1")
    expect(localStorage.getItem("pypsa-sidebar")).toContain("n1")
    render(
      <AuthContext.Provider value={{ ...AUTH, runsEnabled: false }}>
        <MemoryRouter initialEntries={["/projects/A"]}>
          <QueryClientProvider client={testQueryClient()}>
            <SidebarExplorer expanded />
            <AppDialogs />
          </QueryClientProvider>
        </MemoryRouter>
      </AuthContext.Provider>,
    )

    const row = await screen.findByRole("button", { name: /base case/i })
    await userEvent.click(await within(row).findByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    await userEvent.type(await screen.findByRole("textbox"), "Base case")
    await userEvent.click(screen.getByRole("button", { name: "Delete network" }))

    await waitFor(() => expect(localStorage.getItem("pypsa-sidebar")).not.toContain("n1"))
    expect(useShellStore.getState().pins.A?.network ?? []).toEqual([])
  })

  it("fills a hovered run's network and fades the others", async () => {
    routeNetworks([network("n1", "Net one", { run_id: "r1" }), network("n2", "Net two", { run_id: null })])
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
    fetchStub.route("/api/v1/runs/", { data: [runRow("r1", "config/a.yaml")], meta: { ...LIST_META, total: 1, count: 1 } })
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
    render(
      <AuthContext.Provider value={AUTH}>
        <MemoryRouter initialEntries={["/projects/A"]}>
          <QueryClientProvider client={testQueryClient()}>
            <SidebarExplorer expanded />
            <Switch />
          </QueryClientProvider>
        </MemoryRouter>
      </AuthContext.Provider>,
    )
    await screen.findByText("a.yaml")

    await userEvent.click(screen.getByRole("button", { name: "go" }))

    await waitFor(() => expect(screen.queryByText("a.yaml")).not.toBeInTheDocument())
  })
})
