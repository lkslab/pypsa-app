/**
 * The project explorer. Three foldable categories (Reports and Networks fed by
 * a project's contents, Runs by the project's runs list), all uncapped and
 * listed in API order, newest created first, with hover-revealed category
 * actions. These tests pin the fixed category set (no Overview row), the row
 * order, the absence of a filter or sort control, folding, the category
 * actions, the Runs badge, and focused-group active-row highlighting.
 */
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ProjectUrlSync } from "@/features/workspace/WorkspaceShell"
import { queryClient } from "@/lib/api/query-client"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"
import { isUnseenKey, markUnseen, useUnseenStore } from "@/stores/unseen"
import { groupsOf, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { EMPTY_CONTENTS, LIST_META, NETWORK_ENTRY, RUN, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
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

const report = (id: string, name: string, created_at = "2026-01-01T00:00:00Z", updated_at = created_at) => ({
  id,
  name,
  created_at,
  updated_at,
  network_paths: [],
})

const run = (id: string, configfile: string, created_at = "2026-01-01T00:00:00Z") => ({
  id,
  workflow: "https://github.com/PyPSA/pypsa-eur",
  configfile,
  status: "RUNNING" as const,
  created_at,
})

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
  useWorkspaceLayout.setState({ foldedCategories: [], activeSessions: {} })
  useDialogStore.setState({ open: null })
  useUnseenStore.setState({ keys: {}, baseline: {} })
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

describe("SidebarExplorer categories", () => {
  it("renders the Reports, Networks and Runs headings in that order, no Overview row", async () => {
    renderWithRuns([])

    const headings = await screen.findAllByRole("button", { name: /^(Networks|Reports|Runs)$/ })
    expect(headings.map((h) => h.textContent)).toEqual(["Reports", "Networks", "Runs"])
    expect(screen.queryByRole("button", { name: "Overview" })).not.toBeInTheDocument()
  })

  it("renders no Runs heading with runs disabled, even with runs in contents", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, runs: [run("j1", "config/test/config.validator.yaml")] })
    renderExplorer()

    await screen.findByText("Networks")
    expect(screen.queryByText("Runs")).not.toBeInTheDocument()
  })

  it("each category is a labelled group carrying aria-expanded", async () => {
    renderExplorer()

    const heading = await screen.findByRole("button", { name: "Networks" })
    const group = heading.closest("[role='group']")
    expect(group).not.toBeNull()
    expect(group).toHaveAttribute("aria-labelledby", heading.id)
    expect(heading).toHaveAttribute("aria-expanded", "true")
  })

  it("shows the count next to the heading unfolded and while folded", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    renderExplorer()

    await screen.findByText("Net one")
    const heading = screen.getByRole("button", { name: "Networks" })
    expect(heading.parentElement).toHaveTextContent("Networks2")

    await userEvent.click(heading)
    expect(heading.parentElement).toHaveTextContent("Networks2")
    expect(heading).toHaveAttribute("aria-expanded", "false")
  })

  it("folds and unfolds a category without navigating", async () => {
    routeNetworks([network("n1", "Base case")])
    renderExplorer()

    await screen.findByText("Base case")
    await userEvent.click(screen.getByRole("button", { name: "Networks" }))
    expect(useWorkspaceLayout.getState().foldedCategories).toEqual(["Networks"])
    expect(screen.queryByText("Base case")).not.toBeInTheDocument()
    expect(path()).toBe("/projects/A")

    await userEvent.click(screen.getByRole("button", { name: "Networks" }))
    expect(screen.getByText("Base case")).toBeInTheDocument()
    expect(path()).toBe("/projects/A")
  })

  it("renders six networks uncapped, with no Show all control", async () => {
    routeNetworks([1, 2, 3, 4, 5, 6].map((i) => network(`n${i}`, `Net ${i}`)))
    renderExplorer()

    await screen.findByText("Net 1")
    for (const i of [1, 2, 3, 4, 5, 6]) expect(screen.getByText(`Net ${i}`)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /show all/i })).not.toBeInTheDocument()
  })

  it("renders nothing when collapsed", async () => {
    renderExplorer("/projects/A", false)

    await screen.findByTestId("path")
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
  })

  it("renders nothing off a project route and fetches no contents", async () => {
    renderExplorer("/runs/j1")

    await screen.findByTestId("path")
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
    expect(fetchStub.requests.some((r) => r.path.includes("/contents"))).toBe(false)
  })
})

describe("SidebarExplorer row order", () => {
  it("lists each section in API order, newest created first, with no client sort", async () => {
    routeNetworks([network("n2", "Zulu net"), network("n3", "Mike net"), network("n1", "Alpha net")])
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      reports: [
        report("r2", "Zulu report", "2024-05-01T00:00:00Z", "2024-01-01T00:00:00Z"),
        report("r1", "Alpha report", "2024-02-01T00:00:00Z", "2024-09-01T00:00:00Z"),
      ],
    })
    renderWithRuns([
      runRow("j2", "config/zulu.yaml", "2026-03-01T00:00:00Z"),
      runRow("j1", "config/alpha.yaml", "2026-01-01T00:00:00Z"),
    ])

    await screen.findByText("Alpha net")
    await screen.findByText("alpha.yaml")
    const order = ["Zulu report", "Alpha report", "Zulu net", "Mike net", "Alpha net", "zulu.yaml", "alpha.yaml"]
    expect(titlesInOrder(order)).toEqual(order)
  })

  it("has no filter box and no sort menu, and a bare / moves no focus", async () => {
    renderExplorer()
    await screen.findByText("Networks")

    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Sort" })).not.toBeInTheDocument()

    await userEvent.keyboard("/")
    expect(document.body).toHaveFocus()
  })
})

describe("SidebarExplorer category actions", () => {
  it("shows Upload network for an editor and puts the dialog request in the store", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    renderExplorer()

    const importButton = await screen.findByRole("button", { name: "Upload network" })
    await userEvent.click(importButton)

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: "A" })
  })

  it("hides Upload network for a viewer", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    renderExplorer()

    await screen.findByText("Networks")
    expect(screen.queryByRole("button", { name: "Upload network" })).not.toBeInTheDocument()
  })

  it("shows New report for an editor", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    renderExplorer()

    expect(await screen.findByRole("button", { name: "New report" })).toBeInTheDocument()
  })

  it("hides New report for a viewer", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    renderExplorer()

    await screen.findByText("Reports")
    expect(screen.queryByRole("button", { name: "New report" })).not.toBeInTheDocument()
  })

  // createProjectReport invalidates through the app's own singleton query
  // client (lib/api/query-client.ts), not a hook-scoped one, so only this test
  // mounts against that same client rather than the isolated testQueryClient()
  // renderExplorer otherwise uses. `open(desc)`'s membership check reads
  // whatever contents the click's own render closed over, so a brand-new
  // report is a "stranger" at click time and `open` navigates to its URL
  // instead of opening a tab directly; ProjectUrlSync (mounted the same way
  // WorkspaceShell mounts it in the real app) is what settles that URL into a
  // tab once the invalidated contents refetch confirms membership, so it has
  // to be mounted here too for the click to end in a tab.
  it("creates a report on click and opens it as a tab", async () => {
    queryClient.clear()
    // The file's own beforeEach preselects "A" as the active project via a raw
    // setState, which never runs the setActiveProject reducer that seeds its
    // tab slice. ProjectUrlSync's own mount effect calls that reducer too, but
    // its early-return-when-unchanged guard then no-ops since "A" already
    // looks active, leaving projectLocation computing "/" for a sliceless
    // project and redirecting there. Starting from no active project lets
    // ProjectUrlSync's own mount create the slice, the way landing on a
    // project fresh does in the real app.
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
    fetchStub.route("/api/v1/projects/A/contents", () =>
      fetchStub.requests.some((r) => r.method === "POST" && r.path === "/api/v1/reports/")
        ? { ...EMPTY_CONTENTS, reports: [report("r1", "New report")] }
        : EMPTY_CONTENTS,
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
                  <ProjectUrlSync />
                </>
              }
            />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await userEvent.click(await screen.findByRole("button", { name: "New report" }))

    await waitFor(() => {
      const req = fetchStub.requests.find((r) => r.method === "POST" && r.path === "/api/v1/reports/")
      expect(req?.body).toEqual({ name: "New report", project_id: "A", markdown: "" })
    })
    await waitFor(() => expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["report:r1"]))
    queryClient.clear()
  })
})

describe("SidebarExplorer rows", () => {
  it("opens a network row as a tab and marks it active", async () => {
    routeNetworks([network("n1", "Base case")])
    renderExplorer()

    await userEvent.click(await screen.findByText("Base case"))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(screen.getByRole("button", { name: /base case/i })).toHaveAttribute("aria-current", "true")
  })

  it("with two editor groups each showing a tab, only the focused group's row carries aria-current", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            { id: "g1", entries: [{ key: "network:n1", desc: { kind: "network", path: "n1" }, state: {} }], activeKey: "network:n1" },
            { id: "g2", entries: [{ key: "network:n2", desc: { kind: "network", path: "n2" }, state: {} }], activeKey: "network:n2" },
          ],
          focusedGroupId: "g2",
        },
      },
      activeProjectId: "A",
    })
    renderExplorer()

    const rowOne = await screen.findByRole("button", { name: /net one/i })
    const rowTwo = screen.getByRole("button", { name: /net two/i })
    expect(rowOne).not.toHaveAttribute("aria-current")
    expect(rowTwo).toHaveAttribute("aria-current", "true")
  })
})

describe("SidebarExplorer network states", () => {
  beforeEach(() => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
  })

  const grouped = [
    network("networks/upload.record", "upload", { origin: "upload" }),
    network("resources/networks/base_s.record", "base_s"),
    network("results/networks/base_s_39.record", "base_s_39"),
    network("results/networks/solved.record", "solved"),
  ]

  const folderHeadings = () =>
    [...document.querySelectorAll("div.font-mono")].map((el) => el.textContent)

  it("groups the rows no run produced by folder, results/networks then resources/networks then networks, labelled by file name", async () => {
    routeNetworks(grouped)
    renderExplorer()

    await screen.findByText("solved")
    expect(folderHeadings()).toEqual(["results/networks", "resources/networks", "networks"])
    const order = ["base_s_39", "solved", "base_s", "upload"]
    expect(titlesInOrder(order)).toEqual(order)
  })

  it("puts an unknown folder after the known ones, alphabetically", async () => {
    routeNetworks([
      network("zeta/z.record", "z"),
      network("alpha/a.record", "a"),
      network("networks/u.record", "u"),
      network("top.record", "top"),
    ])
    renderExplorer()

    await screen.findByText("top")
    expect(folderHeadings()).toEqual(["networks", "/", "alpha", "zeta"])
  })

  it("shows a converting entry as a disabled row with a spinner, counted in the heading", async () => {
    routeNetworks([
      network("n1", "Base case"),
      network("networks/new.nc", "new", { state: "converting", version: null }),
    ])
    renderExplorer()

    const heading = await screen.findByRole("button", { name: "Networks" })
    await screen.findByText("Converting…")
    expect(heading.parentElement).toHaveTextContent("Networks2")
    const converting = screen.getByTitle("networks/new.nc")
    await userEvent.click(converting)
    expect(groupsOf(useTabStore.getState()).flatMap((g) => g.entries)).toEqual([])
  })

  it("shows a failed entry with its error, disabled and with no delete for a converted file", async () => {
    routeNetworks([
      network("results/networks/bad.nc", "bad", { state: "failed", error: "Not a PyPSA network", origin: "converted", version: null }),
    ])
    renderExplorer()

    expect(await screen.findByText("Not a PyPSA network")).toBeInTheDocument()
    const row = screen.getByTitle("Not a PyPSA network")
    await userEvent.click(row)
    expect(groupsOf(useTabStore.getState()).flatMap((g) => g.entries)).toEqual([])
    expect(screen.queryByRole("button", { name: "Row actions" })).not.toBeInTheDocument()
  })

  it("offers delete only on uploads, raising the confirm with the project and path", async () => {
    routeNetworks([
      network("networks/up.record", "up", { origin: "upload" }),
      network("results/networks/solved.record", "solved"),
    ])
    renderExplorer()

    await screen.findByText("solved")
    await within(screen.getByTitle("up")).findByRole("button", { name: "Row actions" })
    expect(within(screen.getByTitle("solved")).queryByRole("button", { name: "Row actions" })).toBeNull()
    await userEvent.click(within(screen.getByTitle("up")).getByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    expect(useDialogStore.getState().open).toEqual({
      kind: "deleteNetwork",
      projectId: "A",
      path: "networks/up.record",
      label: "up",
    })
  })

  it("lets a failed upload be deleted", async () => {
    routeNetworks([
      network("networks/up.nc", "up", { state: "failed", error: "bad file", origin: "upload", version: null }),
    ])
    renderExplorer()

    await screen.findByText("bad file")
    await userEvent.click(await within(screen.getByTitle("bad file")).findByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "deleteNetwork", path: "networks/up.nc" })
  })

  it("opens a ready row as a tab keyed by its record path", async () => {
    routeNetworks([network("results/networks/solved.record", "solved")])
    renderExplorer()

    await userEvent.click(await screen.findByRole("button", { name: /solved/ }))
    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual([
      "network:results/networks/solved.record",
    ])
  })

  it("says so when the listing cannot load", async () => {
    fetchStub.route(NETWORKS, { detail: "boom" }, 500)
    renderExplorer()

    expect(await screen.findByText("Could not load networks.")).toBeInTheDocument()
  })
})

describe("SidebarExplorer runs", () => {
  it("lists runs newest first by config basename with a relative time", async () => {
    renderWithRuns([
      runRow("r2", "config/zeta.yaml", "2026-03-01T00:00:00Z"),
      runRow("r1", "config/alpha.yaml", "2026-01-01T00:00:00Z"),
    ])

    await screen.findByText("zeta.yaml")
    expect(titlesInOrder(["zeta.yaml", "alpha.yaml"])).toEqual(["zeta.yaml", "alpha.yaml"])
    const row = screen.getByRole("button", { name: /zeta\.yaml/ })
    expect(row).toHaveTextContent(/ago/)
    expect(screen.getAllByRole("img", { name: "Completed" })).toHaveLength(2)
  })

  it("asks the runs list for this project's runs only", async () => {
    renderWithRuns([runRow("r1", "config/a.yaml")])
    await screen.findByText("a.yaml")
    const request = fetchStub.requests.find(
      (r) => r.path === "/api/v1/runs/" && new URL(r.url).searchParams.get("limit") === "500",
    )
    const filter = request && new URL(request.url).searchParams.get("filter_q")
    expect(filter).toContain('"project"')
    expect(filter).toContain('"A"')
  })

  it("opens a run row as a run tab and marks it active", async () => {
    renderWithRuns([runRow("r1", "config/a.yaml")])

    await userEvent.click(await screen.findByText("a.yaml"))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["run:r1"])
    expect(screen.getByRole("button", { name: /a\.yaml/ })).toHaveAttribute("aria-current", "true")
  })

  it("badges the heading with the active count", async () => {
    renderWithRuns([runRow("r1", "config/a.yaml", "2026-01-01T00:00:00Z", "RUNNING")])
    expect(await screen.findByRole("status", { name: "1 active run(s)" })).toBeInTheDocument()
  })

  it("turns the badge red with a note when the newest run failed", async () => {
    renderWithRuns([
      runRow("r2", "config/b.yaml", "2026-02-01T00:00:00Z", "FAILED"),
      runRow("r1", "config/a.yaml", "2026-01-01T00:00:00Z", "RUNNING"),
    ])
    const badge = await screen.findByRole("status", { name: "1 active run(s), latest run failed" })
    expect(badge).toHaveAttribute("data-variant", "destructive")
  })

  it("shows no badge when every run finished cleanly", async () => {
    renderWithRuns([runRow("r1", "config/a.yaml")])
    await screen.findByText("a.yaml")
    expect(screen.queryByRole("status")).not.toBeInTheDocument()
  })

  it("says the assistant starts runs when there are none", async () => {
    renderWithRuns([])
    expect(await screen.findByText("The assistant starts runs.")).toBeInTheDocument()
  })

  it("leads with the open study's planned run, even before any run exists", async () => {
    fetchStub.route("/api/v1/projects/A/planned-run", {
      session_id: "s1",
      name: "Planned run",
      stage: "scoping",
      countries: ["ES", "PT"],
      created_at: "2026-10-23T10:00:00Z",
    })
    renderWithRuns([])
    const row = await screen.findByRole("button", { name: /Planned run/ })
    expect(row).toHaveTextContent("Scoping")
    expect(screen.queryByText("The assistant starts runs.")).not.toBeInTheDocument()
    await userEvent.click(row)
    const entries = useTabStore.getState().projects.A?.groups.flatMap((g) => g.entries) ?? []
    expect(entries.map((e) => e.desc)).toContainEqual({ kind: "planned", sessionId: "s1" })
  })
})

describe("SidebarExplorer row menus", () => {
  beforeEach(() => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "owner"))
  })

  /** Open a row's actions menu by its hover button, once the role allows one. */
  const openRowMenu = async (rowName: RegExp) => {
    const row = await screen.findByRole("button", { name: rowName })
    await userEvent.click(await within(row).findByRole("button", { name: "Row actions" }))
  }

  it("raises the network delete confirm from a network row's menu", async () => {
    routeNetworks([network("n1", "Base case", { origin: "upload" })])
    renderExplorer()

    await openRowMenu(/base case/i)
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    expect(useDialogStore.getState().open).toEqual({
      kind: "deleteNetwork",
      projectId: "A",
      path: "n1",
      label: "Base case",
    })
  })

  it("shows the Project report as a fixed first row, with no pin or menu, and opens it on click", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, reports: [report("rep1", "Overview")] })
    fetchStub.route("/api/v1/projects/A/report", {
      id: "pr1",
      name: "Project report",
      markdown: "",
      project_id: "A",
      effective_role: "editor",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })
    renderExplorer()

    await screen.findByText("Overview")
    const row = screen.getByRole("button", { name: /project report/i })
    const reports = screen.getByRole("group", { name: "Reports" })
    const rows = within(reports).getAllByRole("button").filter((b) => b.getAttribute("title"))
    expect(rows.map((r) => r.getAttribute("title"))).toEqual(["Open the project report", "Overview"])
    expect(within(row).queryByRole("button", { name: /pin/i })).not.toBeInTheDocument()
    expect(within(row).queryByRole("button", { name: "Row actions" })).not.toBeInTheDocument()

    await userEvent.click(row)

    await waitFor(() => expect(fetchStub.requests.some((r) => r.path === "/api/v1/projects/A/report")).toBe(true))
    await waitFor(() =>
      expect(groupsOf(useTabStore.getState())[0]?.entries.map((e) => e.desc)).toEqual([{ kind: "report", reportId: "pr1" }]),
    )
  })

  it("lists the project's own report only as the fixed row, never twice", async () => {
    fetchStub.route("/api/v1/projects/A", { ...projectSummary("A", "Alpha"), report_id: "pr1" })
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      reports: [report("pr1", "Project report"), report("rep1", "Overview")],
    })
    renderExplorer()

    await screen.findByText("Overview")
    expect(screen.getAllByRole("button", { name: /project report/i })).toHaveLength(1)
    expect(within(screen.getByRole("group", { name: "Reports" })).getByText("1")).toBeInTheDocument()
  })

  it("raises the report delete confirm from a report row's menu", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, reports: [report("rep1", "Overview")] })
    renderExplorer()

    await openRowMenu(/overview/i)
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "deleteReport", id: "rep1", label: "Overview" })
  })

  it("offers Cancel and Delete on a live run, Cancel raising the cancel confirm", async () => {
    renderWithRuns([runRow("r1", "config/a.yaml", "2026-01-01T00:00:00Z", "RUNNING")])

    await openRowMenu(/a\.yaml/)
    const items = await screen.findAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual(["Cancel run", "Delete"])
    await userEvent.click(screen.getByRole("menuitem", { name: "Cancel run" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "cancelRun", id: "r1", label: "a.yaml" })
  })

  it("offers only Delete on a finished run", async () => {
    renderWithRuns([runRow("r1", "config/a.yaml")])

    await openRowMenu(/a\.yaml/)
    const items = await screen.findAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual(["Delete"])
    await userEvent.click(items[0])
    expect(useDialogStore.getState().open).toEqual({ kind: "deleteRun", id: "r1", label: "a.yaml" })
  })

  it("opens the same menu on right-click", async () => {
    routeNetworks([network("n1", "Base case", { origin: "upload" })])
    renderExplorer()

    const row = await screen.findByRole("button", { name: /base case/i })
    await within(row).findByRole("button", { name: "Row actions" })
    await userEvent.pointer({ keys: "[MouseRight]", target: row })

    expect(await screen.findByRole("menuitem", { name: "Delete" })).toBeInTheDocument()
  })

  it("gives a viewer no row actions", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    routeNetworks([network("n1", "Base case", { origin: "upload" })])
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, reports: [report("rep1", "Overview")] })
    renderWithRuns([runRow("r1", "config/a.yaml")])

    await screen.findByText("a.yaml")
    await screen.findByText("Base case")
    expect(screen.queryByRole("button", { name: "Row actions" })).not.toBeInTheDocument()
  })

  it("opens the menu without opening the row's tab", async () => {
    routeNetworks([network("n1", "Base case", { origin: "upload" })])
    renderExplorer()

    await openRowMenu(/base case/i)
    await screen.findByRole("menuitem", { name: "Delete" })

    expect(groupsOf(useTabStore.getState())[0]?.entries ?? []).toEqual([])
  })
})

describe("SidebarExplorer runs across a project switch", () => {
  function NavigateTo({ to }: { to: string }) {
    const navigate = useNavigate()
    return <button type="button" onClick={() => navigate(to)}>go</button>
  }

  it("never shows the previous project's runs while the next project's load", async () => {
    fetchStub.route("/api/v1/projects/B/contents", EMPTY_CONTENTS)
    fetchStub.route("/api/v1/runs/", { data: [runRow("r1", "config/a.yaml")], meta: { ...LIST_META, total: 1, count: 1 } })
    // B's runs never answer, so only a placeholder could fill its list.
    const stubbed = globalThis.fetch
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.url
      const filter = new URL(url, "http://x").searchParams.get("filter_q") ?? ""
      return filter.includes('"B"') ? new Promise(() => {}) : stubbed(input, init)
    })
    render(
      <AuthContext.Provider value={AUTH}>
        <MemoryRouter initialEntries={["/projects/A"]}>
          <QueryClientProvider client={testQueryClient()}>
            <SidebarExplorer expanded />
            <NavigateTo to="/projects/B" />
          </QueryClientProvider>
        </MemoryRouter>
      </AuthContext.Provider>,
    )
    await screen.findByText("a.yaml")

    await userEvent.click(screen.getByRole("button", { name: "go" }))

    await waitFor(() => expect(screen.queryByText("a.yaml")).not.toBeInTheDocument())
  })
})

describe("SidebarExplorer links", () => {
  const linkNetwork = (path: string, name: string, run_id: string | null) => network(path, name, { run_id })
  const linkReport = (id: string, name: string, network_paths: string[]) => ({ ...report(id, name), network_paths })

  /** Runs r1/r2; networks n1 (r1), n2 (r2), n3 (no run); report p1 uses n1+n2, p2 uses none. */
  function setup(opts: { tabs?: "network" | "none"; role?: "owner" | "editor" | "viewer" } = {}) {
    routeNetworks([linkNetwork("n1", "Net one", "r1"), linkNetwork("n2", "Net two", "r2"), linkNetwork("n3", "Net three", null)])
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      reports: [linkReport("p1", "Rep one", ["n1", "n2"]), linkReport("p2", "Rep two", [])],
    })
    if (opts.tabs === "network") {
      useTabStore.setState({
        projects: {
          A: {
            groups: [{ id: "g1", entries: [{ key: "network:n1", desc: { kind: "network", path: "n1" }, state: {} }], activeKey: "network:n1" }],
            focusedGroupId: "g1",
          },
        },
        activeProjectId: "A",
      })
    }
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", opts.role ?? "editor"))
    return renderWithRuns([runRow("r1", "config/one.yaml"), runRow("r2", "config/two.yaml")])
  }

  const row = (name: RegExp | string) => screen.getByRole("button", { name })
  const states = () =>
    Object.fromEntries(
      ["Net one", "Net two", "Net three", "Rep one", "Rep two", "one.yaml", "two.yaml"].map((n) => [
        n,
        screen.getByTitle(n).getAttribute("data-link"),
      ]),
    )
  const ready = async () => {
    await screen.findByText("Net one")
    await screen.findByTitle("two.yaml")
    // r2 is the older run, so its group starts folded; the link checks need its row. The
    // click leaves the pointer and focus on the group row, which no link check expects.
    const group = screen.getByTitle("two.yaml · 1 network")
    await userEvent.click(group)
    await userEvent.unhover(group)
    act(() => group.blur())
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Shift" }))
    await screen.findByText("Net two")
  }

  it("hovering a run fills it and its networks, fades the other networks", async () => {
    setup()
    await ready()
    await userEvent.hover(screen.getByTitle("one.yaml"))
    expect(states()).toEqual({
      "Net one": "fill", "Net two": "fade", "Net three": "fade",
      "Rep one": null, "Rep two": null, "one.yaml": "fill", "two.yaml": null,
    })
  })

  it("pinning a hovered run and moving the pointer away leaves no link highlight", async () => {
    setup()
    await ready()
    const run = screen.getByTitle("two.yaml")
    await userEvent.hover(run)
    await userEvent.click(within(run).getByRole("button", { name: "Pin" }))
    await userEvent.unhover(run)
    expect(Object.values(states()).filter(Boolean)).toEqual([])
  })

  it("hovering a report fills it and its networks, fades the other networks", async () => {
    setup()
    await ready()
    await userEvent.hover(screen.getByTitle("Rep one"))
    expect(states()).toEqual({
      "Net one": "fill", "Net two": "fill", "Net three": "fade",
      "Rep one": "fill", "Rep two": null, "one.yaml": null, "two.yaml": null,
    })
  })

  it("hovering a network fills it, its run and reports, fades the other runs and reports", async () => {
    setup()
    await ready()
    await userEvent.hover(screen.getByTitle("Net one"))
    expect(states()).toEqual({
      "Net one": "fill", "Net two": null, "Net three": null,
      "Rep one": "fill", "Rep two": "fade", "one.yaml": "fill", "two.yaml": "fade",
    })
  })

  it("hovering a row with no links fills only that row and fades nothing", async () => {
    setup()
    await ready()
    await userEvent.hover(screen.getByTitle("Net three"))
    expect(states()).toEqual({
      "Net one": null, "Net two": null, "Net three": "fill",
      "Rep one": null, "Rep two": null, "one.yaml": null, "two.yaml": null,
    })
  })

  it("leaving a row clears the highlight", async () => {
    setup()
    await ready()
    await userEvent.hover(screen.getByTitle("Net one"))
    await userEvent.unhover(screen.getByTitle("Net one"))
    expect(Object.values(states()).every((v) => v === null)).toBe(true)
  })

  it("keyboard focus matches hover and blur clears it", async () => {
    setup()
    await ready()
    act(() => row(/Rep one/).focus())
    expect(row(/Rep one/)).toHaveFocus()
    expect(states()["Net two"]).toBe("fill")
    expect(states()["Net three"]).toBe("fade")
    act(() => row(/Rep two/).focus())
    expect(row(/Rep two/)).toHaveFocus()
    expect(states()["Net two"]).toBeNull()
    expect(states()["Rep two"]).toBe("fill")
    act(() => row(/Rep two/).blur())
    expect(Object.values(states()).every((v) => v === null)).toBe(true)
  })

  it("a pointer click does not leave a link source behind after the pointer leaves", async () => {
    setup()
    await ready()
    await userEvent.click(screen.getByTitle("Rep one"))
    await userEvent.unhover(screen.getByTitle("Rep one"))
    expect(Object.values(states()).some((v) => v === "fade")).toBe(false)
  })

  it("a press released off the row does not stop the next keyboard focus from linking", async () => {
    setup()
    await ready()
    await userEvent.pointer([{ keys: "[MouseLeft>]", target: screen.getByTitle("Rep one") }, { target: document.body }, { keys: "[/MouseLeft]" }])
    await userEvent.keyboard("{Tab}")
    act(() => row(/Rep one/).focus())
    expect(states()["Net two"]).toBe("fill")
  })

  it("pointer leaving another row keeps the link source keyboard focus holds", async () => {
    setup()
    await ready()
    act(() => row(/Rep one/).focus())
    await userEvent.hover(screen.getByTitle("Rep two"))
    expect(states()["Rep two"]).toBe("fill")
    await userEvent.unhover(screen.getByTitle("Rep two"))
    expect(states()["Rep one"]).toBe("fill")
    expect(states()["Net two"]).toBe("fill")
    expect(states()["Net three"]).toBe("fade")
  })

  it("hovering a report as a viewer lights its networks", async () => {
    setup({ role: "viewer" })
    await ready()
    await userEvent.hover(screen.getByTitle("Rep one"))
    expect(states()["Rep one"]).toBe("fill")
    expect(states()["Net one"]).toBe("fill")
    expect(states()["Net three"]).toBe("fade")
  })

  it("blur into the row's own actions button keeps the source", async () => {
    setup()
    await ready()
    act(() => row(/Rep one/).focus())
    await userEvent.tab()
    await userEvent.tab()
    expect(screen.getAllByRole("button", { name: "Row actions" })[0]).toHaveFocus()
    expect(states()["Net two"]).toBe("fill")
  })

  it("a focused network tab fills its linked rows and fades nothing", async () => {
    setup({ tabs: "network" })
    await ready()
    expect(states()).toEqual({
      "Net one": "fill", "Net two": null, "Net three": null,
      "Rep one": "fill", "Rep two": null, "one.yaml": "fill", "two.yaml": null,
    })
  })

  it("hovering another row overrides the tab source and leaving restores it", async () => {
    setup({ tabs: "network" })
    await ready()
    await userEvent.hover(screen.getByTitle("Net three"))
    expect(states()["Net one"]).toBeNull()
    expect(states()["Net three"]).toBe("fill")
    await userEvent.unhover(screen.getByTitle("Net three"))
    expect(states()["Net one"]).toBe("fill")
    expect(states()["Net three"]).toBeNull()
    await userEvent.hover(screen.getByTitle("Net two"))
    expect(states()["Rep two"]).toBe("fade")
    expect(states()["Net one"]).toBeNull()
    await userEvent.unhover(screen.getByTitle("Net two"))
    expect(states()["Rep two"]).toBeNull()
    expect(states()["Net one"]).toBe("fill")
  })

  it("only the focused group's tab counts in a split", async () => {
    setup()
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            { id: "g1", entries: [{ key: "network:n1", desc: { kind: "network", path: "n1" }, state: {} }], activeKey: "network:n1" },
            { id: "g2", entries: [], activeKey: null },
          ],
          focusedGroupId: "g2",
        },
      },
      activeProjectId: "A",
    })
    await ready()
    expect(Object.values(states()).every((v) => v === null)).toBe(true)
  })

  it("a network without a source run links to no run", async () => {
    setup()
    await ready()
    await userEvent.hover(screen.getByTitle("Net three"))
    expect(states()["one.yaml"]).toBeNull()
    expect(states()["two.yaml"]).toBeNull()
  })

  it("shows the network count on a report, nothing at zero", async () => {
    setup()
    await ready()
    expect(within(row(/Rep one/)).getByLabelText("2 networks")).toHaveTextContent("2")
    expect(within(row(/Rep two/)).queryByLabelText(/networks/)).toBeNull()
  })

  it("keeps a folded section folded while a linked row is hovered", async () => {
    setup()
    await ready()
    await userEvent.click(screen.getByRole("button", { name: "Networks" }))
    await userEvent.hover(screen.getByTitle("Rep one"))
    expect(screen.queryByText("Net one")).toBeNull()
  })
})

describe("SidebarExplorer run groups", () => {
  const SESSION = ".pypsa-app/sessions/743517b8/runs"
  const bundleRun = (id: string, n: number, created_at: string) => runRow(id, `${SESSION}/${n}/config.yaml`, created_at)
  const results = (n: number) => `results/sessions/743517b8/runs/${n}`
  /** Run 6's records as the backend lists them: each scenario's named network plus the base solve it builds on. */
  const run6 = [
    network(`${results(6)}/annual-100/cfe/annual-100/solved_2030.record`, "annual-100", { run_id: "r6", role: "scenario" }),
    network(`${results(6)}/annual-100/networks/solved_2030.record`, "solved_2030", { run_id: "r6", role: "intermediate" }),
    network(`${results(6)}/hourly-90/cfe/hourly-090/solved_2030.record`, "hourly-90", { run_id: "r6", role: "scenario" }),
    network(`${results(6)}/hourly-90/networks/solved_2030.record`, "solved_2030", { run_id: "r6", role: "intermediate" }),
  ]
  /** Run 5 converted before scenario naming: every record keeps its file's name. */
  const run5 = ["annual-100", "hourly-90"].flatMap((s) => [
    network(`${results(5)}/${s}/cfe/solved_2030.record`, "solved_2030", { run_id: "r5", role: "intermediate" }),
    network(`${results(5)}/${s}/networks/solved_2030.record`, "solved_2030", { run_id: "r5", role: "intermediate" }),
  ])
  const RUNS = [bundleRun("r6", 6, "2026-10-26T12:13:04Z"), bundleRun("r5", 5, "2026-10-26T11:55:50Z")]

  const folderHeadings = () => [...document.querySelectorAll("div.font-mono")].map((el) => el.textContent)
  const groupRow = (title: string) => screen.getByTitle(title)

  beforeEach(() => {
    useWorkspaceLayout.setState({ pins: {} })
  })

  it("opens the newest run and folds the older ones to a labelled row with their count", async () => {
    routeNetworks([...run5, ...run6])
    renderWithRuns(RUNS)

    await screen.findByText("hourly-90")
    expect(groupRow("Run 6 · 4 networks")).toHaveAttribute("aria-expanded", "true")
    expect(groupRow("Run 5 · 4 networks")).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryAllByTitle("solved_2030")).toHaveLength(0)
    expect(folderHeadings()).toEqual([])
    const order = ["Run 6 · 4 networks", "annual-100", "hourly-90", "Run 5 · 4 networks"]
    expect(titlesInOrder(order)).toEqual(order)
  })

  it("unfolds an older run on click and folds the newest, without opening a tab", async () => {
    routeNetworks([...run5, ...run6])
    renderWithRuns(RUNS)

    await screen.findByText("hourly-90")
    await userEvent.click(groupRow("Run 5 · 4 networks"))
    expect(groupRow("Run 5 · 4 networks")).toHaveAttribute("aria-expanded", "true")
    // Run 5 has no scenario row to lead with, so all four of its base solves list.
    expect(screen.getAllByTitle("solved_2030")).toHaveLength(4)
    expect(screen.queryByTitle(/more networks of Run 5/)).toBeNull()

    await userEvent.click(groupRow("Run 6 · 4 networks"))
    expect(groupRow("Run 6 · 4 networks")).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("hourly-90")).toBeNull()
    expect(groupsOf(useTabStore.getState()).flatMap((g) => g.entries)).toEqual([])
  })

  it("leads an open run with its scenario rows and folds the base solves under N more", async () => {
    routeNetworks(run6)
    renderWithRuns(RUNS)

    await screen.findByText("hourly-90")
    const more = screen.getByTitle("2 more networks of Run 6")
    expect(more).toHaveTextContent("2 more")
    expect(screen.queryAllByTitle("solved_2030")).toHaveLength(0)

    await userEvent.click(more)
    expect(screen.queryByTitle("2 more networks of Run 6")).toBeNull()
    const order = ["annual-100", "hourly-90", "solved_2030", "solved_2030"]
    expect(titlesInOrder(order)).toEqual(order)
    await userEvent.click(screen.getAllByTitle("solved_2030")[0])
    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual([
      `network:${results(6)}/annual-100/networks/solved_2030.record`,
    ])
  })

  it("lists the records no run produced first, under their folders, then the run groups", async () => {
    routeNetworks([
      ...run6,
      network("networks/upload.record", "upload", { origin: "upload" }),
      network("results/networks/solved.record", "solved"),
    ])
    renderWithRuns(RUNS)

    await screen.findByText("hourly-90")
    expect(folderHeadings()).toEqual(["results/networks", "networks"])
    const order = ["solved", "upload", "Run 6 · 4 networks", "annual-100", "hourly-90"]
    expect(titlesInOrder(order)).toEqual(order)
  })

  it("floats a pinned scenario network above the separator and takes it out of its run's count", async () => {
    useWorkspaceLayout.setState({ pins: { A: { network: [run6[2].path] } } })
    routeNetworks(run6)
    renderWithRuns(RUNS)

    await screen.findByText("annual-100")
    expect(screen.getByRole("separator")).toBeInTheDocument()
    const order = ["hourly-90", "Run 6 · 3 networks", "annual-100"]
    expect(titlesInOrder(order)).toEqual(order)
    expect(within(screen.getByTitle("hourly-90")).getByRole("button", { name: "Unpin" })).toBeInTheDocument()
  })

  it("labels a run the runs list does not know by its id, after the known runs", async () => {
    routeNetworks([...run6, network("results/other/solved.record", "other", { run_id: "0123456789ab" })])
    renderWithRuns(RUNS)

    await screen.findByText("hourly-90")
    const order = ["Run 6 · 4 networks", "Run 01234567 · 1 network"]
    expect(titlesInOrder(order)).toEqual(order)
    expect(screen.queryByText("other")).toBeNull()
  })

  it("shows no run group until the runs list is in, the loose rows meanwhile", async () => {
    routeNetworks([...run6, network("networks/upload.record", "upload", { origin: "upload" })])
    fetchStub.route("/api/v1/runs/", () => new Promise<never>(() => {}))
    renderExplorer("/projects/A", true, true)

    await screen.findByText("upload")
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.queryByText("hourly-90")).toBeNull()
    expect(screen.queryByTitle(/ · \d+ networks?$/)).toBeNull()
  })

  it("groups by run without a runs list, labelling the run by its id", async () => {
    routeNetworks([network("results/r/solved.record", "solved", { run_id: "abcdef0123456789" })])
    renderExplorer()

    await screen.findByText("solved")
    expect(groupRow("Run abcdef01 · 1 network")).toHaveAttribute("aria-expanded", "true")
  })

  it("hovering a run's group row lights the run in Runs", async () => {
    routeNetworks(run6)
    renderWithRuns(RUNS)

    await screen.findByText("hourly-90")
    await screen.findByTitle("Run 6")
    await userEvent.hover(groupRow("Run 6 · 4 networks"))
    expect(screen.getByTitle("Run 6")).toHaveAttribute("data-link", "fill")
    expect(screen.getByTitle("Run 5")).not.toHaveAttribute("data-link")
    expect(screen.getByTitle("annual-100")).toHaveAttribute("data-link", "fill")
  })
})

describe("SidebarExplorer pins", () => {
  const pinNetworks = [network("n1", "Net one"), network("n2", "Net two"), network("n3", "Net three")]

  beforeEach(() => {
    useWorkspaceLayout.setState({ pins: {} })
    routeNetworks(pinNetworks)
  })

  const netTitles = () => titlesInOrder(["Net one", "Net two", "Net three"])
  const rowOf = (title: string) => screen.getByTitle(title)
  const pinOf = (title: string) => within(rowOf(title)).getByRole("button", { name: "Pin" })

  it("pinning a network moves it to the top above a separator with a visible Unpin", async () => {
    renderExplorer()
    await screen.findByText("Net one")
    expect(screen.queryByRole("separator")).not.toBeInTheDocument()

    await userEvent.click(pinOf("Net three"))

    expect(netTitles()).toEqual(["Net three", "Net one", "Net two"])
    expect(screen.getAllByRole("separator")).toHaveLength(1)
    expect(within(rowOf("Net three")).getByRole("button", { name: "Unpin" })).toHaveAttribute("aria-pressed", "true")
    expect(groupsOf(useTabStore.getState())[0]?.entries ?? []).toEqual([])
  })

  it("unpinning returns the row to its newest-first place and drops the separator", async () => {
    renderExplorer()
    await screen.findByText("Net one")
    await userEvent.click(pinOf("Net three"))
    await userEvent.click(within(rowOf("Net three")).getByRole("button", { name: "Unpin" }))

    expect(netTitles()).toEqual(["Net one", "Net two", "Net three"])
    expect(screen.queryByRole("separator")).not.toBeInTheDocument()
  })

  it("keeps newest-first order between two pinned rows", async () => {
    renderExplorer()
    await screen.findByText("Net one")
    await userEvent.click(pinOf("Net three"))
    await userEvent.click(pinOf("Net two"))

    expect(netTitles()).toEqual(["Net two", "Net three", "Net one"])
  })

  it("keeps pins per project and across a rehydrate", async () => {
    renderExplorer()
    await screen.findByText("Net one")
    await userEvent.click(pinOf("Net two"))

    const persisted = localStorage.getItem("pypsa-workspace-layout")!
    useWorkspaceLayout.setState({ pins: {} })
    localStorage.setItem("pypsa-workspace-layout", persisted)
    await act(() => useWorkspaceLayout.persist.rehydrate())
    expect(netTitles()[0]).toBe("Net two")

    fetchStub.route("/api/v1/projects/B/networks", { data: pinNetworks })
    cleanup()
    renderExplorer("/projects/B")
    await screen.findByText("Net one")
    expect(netTitles()).toEqual(["Net one", "Net two", "Net three"])
    expect(screen.queryByRole("separator")).not.toBeInTheDocument()
  })

  it("does not render a pinned id missing from contents and prunes it from storage", async () => {
    useWorkspaceLayout.setState({ pins: { A: { network: ["gone", "n2"] } } })
    renderExplorer()
    await screen.findByText("Net one")

    expect(netTitles()).toEqual(["Net two", "Net one", "Net three"])
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem("pypsa-workspace-layout")!).state.pins).toEqual({ A: { network: ["n2"] } }),
    )
  })

  it("lets a viewer pin and unpin", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    renderExplorer()
    await screen.findByText("Net one")

    await userEvent.click(pinOf("Net two"))
    expect(netTitles()[0]).toBe("Net two")
    await userEvent.click(within(rowOf("Net two")).getByRole("button", { name: "Unpin" }))
    expect(netTitles()).toEqual(["Net one", "Net two", "Net three"])
  })

  it("keeps a pinned run in links: hovering it fills its networks", async () => {
    routeNetworks([network("n1", "Net one", { run_id: "r1" }), network("n2", "Net two")])
    useWorkspaceLayout.setState({ pins: { A: { run: ["r2"] } } })
    renderWithRuns([runRow("r1", "config/one.yaml"), runRow("r2", "config/two.yaml")])
    await screen.findByText("Net one")
    await screen.findByTitle(/two.yaml/)
    await userEvent.click(within(screen.getByTitle("two.yaml")).getByRole("button", { name: "Unpin" }))
    await userEvent.click(within(screen.getByTitle("one.yaml")).getByRole("button", { name: "Pin" }))

    await userEvent.hover(screen.getByTitle("one.yaml"))
    expect(screen.getByTitle("Net one")).toHaveAttribute("data-link", "fill")
    expect(screen.getByTitle("Net two")).toHaveAttribute("data-link", "fade")
  })

  it("does not prune a pinned run when the runs list is truncated", async () => {
    useWorkspaceLayout.setState({ pins: { A: { run: ["old"] } } })
    fetchStub.route("/api/v1/runs/", {
      data: [runRow("r1", "config/one.yaml")],
      meta: { ...LIST_META, total: 600, count: 1 },
    })
    renderExplorer("/projects/A", true, true)
    await screen.findByTitle(/one.yaml/)
    await new Promise((r) => setTimeout(r, 50))
    expect(useWorkspaceLayout.getState().pins).toEqual({ A: { run: ["old"] } })
  })

  it("keeps a folder's heading on its first unpinned row when the first entry is pinned", async () => {
    useWorkspaceLayout.setState({ pins: { A: { network: ["results/networks/a.record"] } } })
    routeNetworks([
      network("results/networks/a.record", "a"),
      network("results/networks/b.record", "b"),
      network("networks/c.record", "c"),
    ])
    renderExplorer()
    await screen.findByText("b")
    expect([...document.querySelectorAll("div.font-mono")].map((el) => el.textContent)).toEqual([
      "results/networks",
      "networks",
    ])
  })

  it("keeps a pin on a network that goes converting", async () => {
    useWorkspaceLayout.setState({ pins: { A: { network: ["n2"] } } })
    routeNetworks([network("n1", "Net one"), network("n2", "Net two", { state: "converting", version: null })])
    renderExplorer()
    await screen.findByText("Net one")
    await new Promise((r) => setTimeout(r, 50))
    expect(useWorkspaceLayout.getState().pins).toEqual({ A: { network: ["n2"] } })
  })

  it("separates an all-pinned network list from a converting row", async () => {
    useWorkspaceLayout.setState({ pins: { A: { network: ["n1", "n2", "n3"] } } })
    routeNetworks([...pinNetworks, network("networks/importing.nc", "importing", { state: "converting", version: null })])
    renderExplorer()
    await screen.findByText("Net one")
    await screen.findByText("importing")
    expect(screen.getAllByRole("separator")).toHaveLength(1)
  })

  it("keeps network and report pins while contents and listing are loading", async () => {
    useWorkspaceLayout.setState({ pins: { A: { network: ["n2"], report: ["p1"] } } })
    fetchStub.route("/api/v1/projects/A/contents", () => new Promise<never>(() => {}))
    fetchStub.route(NETWORKS, () => new Promise<never>(() => {}))
    renderExplorer()
    await screen.findByText("Networks")
    await new Promise((r) => setTimeout(r, 50))
    expect(useWorkspaceLayout.getState().pins).toEqual({ A: { network: ["n2"], report: ["p1"] } })
  })

  it("keeps network and report pins when contents and listing fail to load", async () => {
    useWorkspaceLayout.setState({ pins: { A: { network: ["n2"], report: ["p1"] } } })
    fetchStub.route("/api/v1/projects/A/contents", { detail: "boom" }, 500)
    fetchStub.route(NETWORKS, { detail: "boom" }, 500)
    renderExplorer()
    await screen.findByText("Networks")
    await new Promise((r) => setTimeout(r, 50))
    expect(useWorkspaceLayout.getState().pins).toEqual({ A: { network: ["n2"], report: ["p1"] } })
  })

  it("prunes a dead run pin from a complete runs list", async () => {
    useWorkspaceLayout.setState({ pins: { A: { run: ["dead", "r1"] } } })
    renderWithRuns([runRow("r1", "config/one.yaml")])
    await screen.findByTitle(/one.yaml/)
    await waitFor(() => expect(useWorkspaceLayout.getState().pins).toEqual({ A: { run: ["r1"] } }))
  })

  it("keeps the row's link source when focus moves to its pin button", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      reports: [{ ...report("p1", "Rep one"), network_paths: ["n1"] }],
    })
    renderExplorer()
    await screen.findByText("Net one")
    act(() => screen.getByRole("button", { name: /Rep one/ }).focus())
    act(() => within(screen.getByTitle("Rep one")).getByRole("button", { name: "Pin" }).focus())
    expect(screen.getByTitle("Net one")).toHaveAttribute("data-link", "fill")
    expect(screen.getByTitle("Net two")).toHaveAttribute("data-link", "fade")
  })
})

describe("SidebarExplorer unseen figures", () => {
  it("dots a ready network row whose tab has unseen results, and a click opens the tab without clearing it", async () => {
    routeNetworks([network("n1", "Base case"), network("n2", "Other")])
    markUnseen("network:n1", "results")
    renderExplorer()

    const row = await screen.findByRole("button", { name: /base case/i })
    expect(within(row).getByRole("status", { name: "New results" })).toBeInTheDocument()
    expect(within(screen.getByRole("button", { name: /other/i })).queryByRole("status")).not.toBeInTheDocument()

    await userEvent.click(row)
    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    // Only the board's mount clears: the row keeps its dot until Results is looked at.
    expect(isUnseenKey("network:n1")).toBe(true)
    expect(within(row).getByRole("status", { name: "New results" })).toBeInTheDocument()
  })

  it("dots a run's group header in Networks and its row in Runs while the run tab has unseen figures", async () => {
    routeNetworks([network("n1", "Net one", { run_id: "r1" })])
    markUnseen("run:r1", "results")
    renderWithRuns([runRow("r1", "config/one.yaml")])

    await screen.findByText("Net one")
    const group = screen.getByTitle("one.yaml · 1 network")
    expect(within(group).getByRole("status", { name: "New results" })).toBeInTheDocument()
    const runRowEl = screen.getByTitle("one.yaml")
    expect(within(runRowEl).getByRole("status", { name: "New results" })).toBeInTheDocument()
    expect(within(screen.getByTitle("Net one")).queryByRole("status")).not.toBeInTheDocument()

    act(() => useUnseenStore.getState().clear("run:r1", "results"))
    await waitFor(() => expect(screen.queryByRole("status", { name: "New results" })).not.toBeInTheDocument())
  })
})
