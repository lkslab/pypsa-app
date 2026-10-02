/**
 * The project explorer. A filter box with a sort menu, three foldable
 * categories (Networks and Reports fed by a project's contents, Runs by the
 * project's runs list), all uncapped, with hover-revealed category actions and
 * highlighted filter matches. These tests pin the fixed category set (no
 * Overview row), the sort orders, folding, filtering, the category actions,
 * the Runs badge, and focused-group active-row highlighting.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ProjectUrlSync } from "@/features/workspace/WorkspaceShell"
import { queryClient } from "@/lib/api/query-client"
import { NETWORK_IMPORT_KEY } from "@/lib/api/queries/networks"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"
import { groupsOf, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { EMPTY_CONTENTS, LIST_META, RUN, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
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

const network = (id: string, name: string, created_at = "2026-01-01T00:00:00Z") => ({ id, name, created_at, source_run_id: null })

const report = (id: string, name: string, created_at = "2026-01-01T00:00:00Z", updated_at = created_at) => ({
  id,
  name,
  created_at,
  updated_at,
  network_ids: [],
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
  agent: "unavailable",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

let fetchStub: FetchStub

beforeEach(() => {
  fetchStub = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "A" })
  useWorkspaceLayout.setState({ foldedCategories: [], activeSessions: {}, explorerSort: "newest" })
  useDialogStore.setState({ open: null })
  fetchStub.route(PROJECTS, projectList("A", "Alpha"))
  fetchStub.route("/api/v1/projects/A/contents", EMPTY_CONTENTS)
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

/** The title attributes of a category's rows, in DOM order, so a sort order can be asserted. */
const titlesInOrder = (titles: string[]): string[] =>
  [...document.querySelectorAll("[title]")]
    .map((el) => el.getAttribute("title") ?? "")
    .filter((t) => titles.includes(t))

describe("SidebarExplorer categories", () => {
  it("renders the Networks, Reports and Runs headings in that order, no Overview row", async () => {
    renderWithRuns([])

    const headings = await screen.findAllByRole("button", { name: /^(Networks|Reports|Runs)$/ })
    expect(headings.map((h) => h.textContent)).toEqual(["Networks", "Reports", "Runs"])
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
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [network("n1", "Net one"), network("n2", "Net two")],
    })
    renderExplorer()

    await screen.findByText("Net one")
    const heading = screen.getByRole("button", { name: "Networks" })
    expect(heading.parentElement).toHaveTextContent("Networks2")

    await userEvent.click(heading)
    expect(heading.parentElement).toHaveTextContent("Networks2")
    expect(heading).toHaveAttribute("aria-expanded", "false")
  })

  it("folds and unfolds a category without navigating", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [network("n1", "Base case")] })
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
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [1, 2, 3, 4, 5, 6].map((i) => network(`n${i}`, `Net ${i}`)),
    })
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

describe("SidebarExplorer sort", () => {
  it("orders newest first by default", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [
        network("n1", "Alpha", "2024-01-01T00:00:00Z"),
        network("n2", "Beta", "2024-06-01T00:00:00Z"),
        network("n3", "Gamma", "2024-03-01T00:00:00Z"),
      ],
    })
    renderExplorer()

    await screen.findByText("Alpha")
    expect(titlesInOrder(["Beta", "Gamma", "Alpha"])).toEqual(["Beta", "Gamma", "Alpha"])
  })

  it("picking Name reorders alphabetically, numeric-aware, and writes explorerSort to the store", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [network("n1", "base_s_128"), network("n2", "base_s_39"), network("n3", "Base_s_2")],
    })
    renderExplorer()

    await screen.findByText("base_s_128")
    await userEvent.click(screen.getByRole("button", { name: "Sort" }))
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "Name" }))

    expect(useWorkspaceLayout.getState().explorerSort).toBe("name")
    expect(titlesInOrder(["Base_s_2", "base_s_39", "base_s_128"])).toEqual(["Base_s_2", "base_s_39", "base_s_128"])
  })

  it("Recently modified orders reports by updated_at and networks by created_at", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [network("n1", "Older", "2024-01-01T00:00:00Z"), network("n2", "Newer", "2024-04-01T00:00:00Z")],
      reports: [
        report("r1", "Touched recently", "2024-01-01T00:00:00Z", "2024-05-01T00:00:00Z"),
        report("r2", "Made recently", "2024-04-01T00:00:00Z", "2024-02-01T00:00:00Z"),
      ],
    })
    renderExplorer()

    await screen.findByText("Older")
    await userEvent.click(screen.getByRole("button", { name: "Sort" }))
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "Recently modified" }))

    expect(useWorkspaceLayout.getState().explorerSort).toBe("modified")
    // Networks have no modifiedAt accessor, so they fall back to created_at, same as newest.
    expect(titlesInOrder(["Newer", "Older"])).toEqual(["Newer", "Older"])
    // Reports order by updated_at, the opposite of their created_at order.
    expect(titlesInOrder(["Touched recently", "Made recently"])).toEqual(["Touched recently", "Made recently"])
  })
})

describe("SidebarExplorer filter", () => {
  it("narrows both categories to case-insensitive matches, highlighted, and force-folds a zero-match category", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [network("n1", "lv1-scenario"), network("n2", "Base case")],
      reports: [report("r1", "Other report")],
    })
    renderExplorer()

    await screen.findByText("Base case")
    await userEvent.type(screen.getByLabelText("Filter project"), "lv1")

    expect(screen.getByTitle("lv1-scenario")).toBeInTheDocument()
    expect(screen.queryByText("Base case")).not.toBeInTheDocument()
    const marks = document.querySelectorAll("mark")
    expect(marks.length).toBeGreaterThan(0)
    expect([...marks].some((m) => m.textContent?.toLowerCase() === "lv1")).toBe(true)

    const reportsHeading = screen.getByRole("button", { name: "Reports" })
    expect(reportsHeading).toHaveAttribute("aria-expanded", "false")
    expect(reportsHeading.parentElement).toHaveTextContent("Reports0")
    expect(useWorkspaceLayout.getState().foldedCategories).toEqual([])
  })

  it("clicking a filter-forced-shut heading does not write to the stored fold", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [network("n1", "lv1-scenario")],
    })
    renderExplorer()

    await screen.findByText("lv1-scenario")
    await userEvent.type(screen.getByLabelText("Filter project"), "lv1")

    const reportsHeading = screen.getByRole("button", { name: "Reports" })
    expect(reportsHeading).toHaveAttribute("aria-expanded", "false")
    await userEvent.click(reportsHeading)

    // Still visually folded (the filter still matches nothing) and the store
    // never recorded the click, so clearing the filter leaves Reports open.
    expect(reportsHeading).toHaveAttribute("aria-expanded", "false")
    expect(useWorkspaceLayout.getState().foldedCategories).toEqual([])
  })

  it("/ focuses the filter and Escape clears it", async () => {
    renderExplorer()
    await screen.findByText("Networks")

    await userEvent.keyboard("/")
    const input = screen.getByLabelText("Filter project")
    expect(input).toHaveFocus()

    await userEvent.type(input, "lv1")
    expect(input).toHaveValue("lv1")

    await userEvent.keyboard("{Escape}")
    expect(input).toHaveValue("")
    expect(input).not.toHaveFocus()
  })

  it("a bare / typed inside another input stays there instead of stealing focus", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [network("n1", "Base case")] })
    renderExplorer()
    await screen.findByText("Base case")

    document.body.insertAdjacentHTML("beforeend", '<input aria-label="Other field" />')
    const other = screen.getByLabelText("Other field")
    other.focus()
    await userEvent.keyboard("/")

    expect(other).toHaveFocus()
    expect(screen.getByLabelText("Filter project")).not.toHaveFocus()
    other.remove()
  })

  it("leaves a modified / (e.g. Cmd+/) alone, not stealing focus for the filter", async () => {
    renderExplorer()
    await screen.findByText("Networks")

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "/", metaKey: true, bubbles: true }))
    expect(screen.getByLabelText("Filter project")).not.toHaveFocus()
  })
})

describe("SidebarExplorer category actions", () => {
  it("shows Import network for an editor and puts the dialog request in the store", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    renderExplorer()

    const importButton = await screen.findByRole("button", { name: "Import network" })
    await userEvent.click(importButton)

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: "A" })
  })

  it("hides Import network for a viewer", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    renderExplorer()

    await screen.findByText("Networks")
    expect(screen.queryByRole("button", { name: "Import network" })).not.toBeInTheDocument()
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
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [network("n1", "Base case")] })
    renderExplorer()

    await userEvent.click(await screen.findByText("Base case"))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(screen.getByRole("button", { name: /base case/i })).toHaveAttribute("aria-current", "true")
  })

  it("with two editor groups each showing a tab, only the focused group's row carries aria-current", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [network("n1", "Net one"), network("n2", "Net two")],
    })
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            { id: "g1", entries: [{ key: "network:n1", desc: { kind: "network", networkId: "n1" }, state: {} }], activeKey: "network:n1" },
            { id: "g2", entries: [{ key: "network:n2", desc: { kind: "network", networkId: "n2" }, state: {} }], activeKey: "network:n2" },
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

describe("SidebarExplorer pending imports", () => {
  it("shows a spinner row labelled with the file name for this project, not another", async () => {
    renderExplorer()
    await screen.findByText("Networks")

    const mutationA = queryClient.getMutationCache().build(queryClient, {
      mutationKey: NETWORK_IMPORT_KEY,
      mutationFn: () => new Promise(() => {}),
    })
    void mutationA.execute({ file: new File(["x"], "network-a.nc"), projectId: "A" })

    const mutationB = queryClient.getMutationCache().build(queryClient, {
      mutationKey: NETWORK_IMPORT_KEY,
      mutationFn: () => new Promise(() => {}),
    })
    void mutationB.execute({ file: new File(["x"], "network-b.nc"), projectId: "other" })

    render(
      <MemoryRouter initialEntries={["/projects/A"]}>
        <QueryClientProvider client={queryClient}>
          <SidebarExplorer expanded />
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await waitFor(() => expect(screen.getAllByText("network-a.nc").length).toBeGreaterThan(0))
    expect(screen.queryByText("network-b.nc")).not.toBeInTheDocument()
    expect(screen.getAllByText("Importing…").length).toBeGreaterThan(0)
    queryClient.getMutationCache().clear()
    queryClient.clear()
  })

  it("filters pending rows by the query, like resolved networks", async () => {
    const mutation = queryClient.getMutationCache().build(queryClient, {
      mutationKey: NETWORK_IMPORT_KEY,
      mutationFn: () => new Promise(() => {}),
    })
    void mutation.execute({ file: new File(["x"], "other.nc"), projectId: "A" })

    render(
      <MemoryRouter initialEntries={["/projects/A"]}>
        <QueryClientProvider client={queryClient}>
          <SidebarExplorer expanded />
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await waitFor(() => expect(screen.getAllByText("other.nc").length).toBeGreaterThan(0))
    await userEvent.type(screen.getByLabelText("Filter project"), "lv1")
    expect(screen.queryByText("other.nc")).not.toBeInTheDocument()

    queryClient.getMutationCache().clear()
    queryClient.clear()
  })

  it("shows a spinner row labelled with the file name, counted toward the folded Networks count", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [network("n1", "Base case")] })
    const mutation = queryClient.getMutationCache().build(queryClient, {
      mutationKey: NETWORK_IMPORT_KEY,
      mutationFn: () => new Promise(() => {}),
    })
    void mutation.execute({ file: new File(["x"], "importing.nc"), projectId: "A" })

    render(
      <MemoryRouter initialEntries={["/projects/A"]}>
        <QueryClientProvider client={queryClient}>
          <SidebarExplorer expanded />
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await screen.findByText("Base case")
    await waitFor(() => expect(screen.getAllByText("importing.nc").length).toBeGreaterThan(0))
    const heading = screen.getByRole("button", { name: "Networks" })
    // 1 resolved network + 1 pending import.
    expect(heading.parentElement).toHaveTextContent("Networks2")

    queryClient.getMutationCache().clear()
    queryClient.clear()
  })
})

describe("SidebarExplorer runs", () => {
  it("lists runs newest first by config basename with a relative time, ignoring the Name sort", async () => {
    useWorkspaceLayout.setState({ explorerSort: "name" })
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

  it("narrows runs by the filter and folds the category on zero matches", async () => {
    renderWithRuns([runRow("r1", "config/alpha.yaml"), runRow("r2", "config/beta.yaml")])
    await screen.findByText("alpha.yaml")

    const filter = screen.getByRole("textbox", { name: "Filter project" })
    await userEvent.type(filter, "bet")
    await waitFor(() => expect(screen.queryByTitle("alpha.yaml")).not.toBeInTheDocument())
    expect(screen.getByTitle("beta.yaml")).toBeInTheDocument()

    await userEvent.clear(filter)
    await userEvent.type(filter, "nomatch")
    await waitFor(() => expect(screen.getByRole("button", { name: "Runs" })).toHaveAttribute("aria-expanded", "false"))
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
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [network("n1", "Base case")] })
    renderExplorer()

    await openRowMenu(/base case/i)
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "deleteNetwork", id: "n1", label: "Base case" })
  })

  it("raises the report delete confirm from a report row's menu", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, reports: [report("rep1", "Findings")] })
    renderExplorer()

    await openRowMenu(/findings/i)
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "deleteReport", id: "rep1", label: "Findings" })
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
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [network("n1", "Base case")] })
    renderExplorer()

    const row = await screen.findByRole("button", { name: /base case/i })
    await within(row).findByRole("button", { name: "Row actions" })
    await userEvent.pointer({ keys: "[MouseRight]", target: row })

    expect(await screen.findByRole("menuitem", { name: "Delete" })).toBeInTheDocument()
  })

  it("gives a viewer no row actions", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [network("n1", "Base case")],
      reports: [report("rep1", "Findings")],
    })
    renderWithRuns([runRow("r1", "config/a.yaml")])

    await screen.findByText("a.yaml")
    await screen.findByText("Base case")
    expect(screen.queryByRole("button", { name: "Row actions" })).not.toBeInTheDocument()
  })

  it("opens the menu without opening the row's tab", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [network("n1", "Base case")] })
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
