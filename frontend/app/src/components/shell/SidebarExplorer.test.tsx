/**
 * The project explorer. An Overview row, three foldable categories fed by a
 * project's contents, a filter box, and pending-import rows. These tests pin
 * the fixed category set, folding, filtering and caps, the ported
 * network/report rows, runs opening the run page, and the missing Files category.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, Route, Routes, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ProjectUrlSync } from "@/features/workspace/WorkspaceShell"
import { queryClient } from "@/lib/api/query-client"
import { NETWORK_IMPORT_KEY } from "@/lib/api/queries/networks"
import { groupsOf, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { EMPTY_CONTENTS, LIST_META, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { SidebarExplorer } from "./SidebarExplorer"

const PROJECTS = "/api/v1/projects/"

const projectSummary = (id: string, name: string, effective_role: "owner" | "editor" | "viewer" = "owner") => ({
  id,
  name,
  effective_role,
  instance_visible: false,
  is_personal: false,
  via_admin: false,
  path_missing: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

const projectList = (id: string, name: string, effective_role: "owner" | "editor" | "viewer" = "owner") => ({
  data: [projectSummary(id, name, effective_role)],
  meta: { ...LIST_META, total: 1, count: 1 },
})

const run = (id: string, configfile: string, createdAt = "2026-01-01T00:00:00Z") => ({
  id,
  workflow: "https://github.com/PyPSA/pypsa-eur",
  configfile,
  status: "RUNNING" as const,
  created_at: createdAt,
})

let fetchStub: FetchStub

beforeEach(() => {
  fetchStub = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "A" })
  useWorkspaceLayout.setState({ foldedCategories: [], activeSessions: {} })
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

function renderExplorer(initialPath = "/projects/A", expanded = true) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <QueryClientProvider client={testQueryClient()}>
        <SidebarExplorer expanded={expanded} />
        <Probe />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe("SidebarExplorer categories", () => {
  it("renders exactly the Networks, Runs and Reports category headings", async () => {
    renderExplorer()

    await screen.findByText("Networks")
    expect(screen.getByText("Runs")).toBeInTheDocument()
    expect(screen.getByText("Reports")).toBeInTheDocument()
    expect(screen.queryByText("Chats")).not.toBeInTheDocument()
  })

  it("offers no New chat control inside the explorer for an owner", async () => {
    renderExplorer()

    await screen.findByText("Networks")
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument()
  })

  it("each category is a labelled group carrying aria-expanded", async () => {
    renderExplorer()

    const heading = await screen.findByRole("button", { name: /networks/i })
    const group = heading.closest("[role='group']")
    expect(group).not.toBeNull()
    expect(group).toHaveAttribute("aria-labelledby", heading.id)
    expect(heading).toHaveAttribute("aria-expanded", "true")
  })

  it("shows 0 on a folded empty category", async () => {
    renderExplorer()

    await screen.findByText("Networks")
    await userEvent.click(screen.getByRole("button", { name: /networks/i }))
    expect(screen.getByText("0")).toBeInTheDocument()
  })

  it("folds and unfolds a category without navigating", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [{ id: "n1", name: "Base case" }] })
    renderExplorer()

    await screen.findByText("Base case")
    await userEvent.click(screen.getByRole("button", { name: /networks/i }))
    expect(useWorkspaceLayout.getState().foldedCategories).toEqual(["Networks"])
    expect(screen.queryByText("Base case")).not.toBeInTheDocument()
    expect(path()).toBe("/projects/A")

    await userEvent.click(screen.getByRole("button", { name: /networks/i }))
    expect(screen.getByText("Base case")).toBeInTheDocument()
    expect(path()).toBe("/projects/A")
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

  it("renders no Files category even when the workdir has entries", async () => {
    fetchStub.route("/api/v1/projects/A/workdir", {
      path: "",
      entries: [{ name: "results", path: "results", kind: "dir", size: null }],
    })
    renderExplorer()

    await screen.findByText("Networks")
    expect(screen.queryByText("Files")).not.toBeInTheDocument()
    expect(fetchStub.requests.some((r) => r.path.includes("/workdir"))).toBe(false)
  })
})

describe("SidebarExplorer Overview row", () => {
  it("navigates to the overview route", async () => {
    renderExplorer()

    await userEvent.click(await screen.findByRole("button", { name: "Overview" }))
    expect(path()).toBe("/projects/A/overview")
  })

  it("is active on the overview page", async () => {
    renderExplorer("/projects/A/overview")

    expect(await screen.findByRole("button", { name: "Overview" })).toHaveAttribute("aria-current", "true")
  })

  it("is active on the bare project route with an empty editor", async () => {
    renderExplorer("/projects/A")

    expect(await screen.findByRole("button", { name: "Overview" })).toHaveAttribute("aria-current", "true")
  })
})

describe("SidebarExplorer rows", () => {
  it("opens a network row as a tab and marks it active", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [{ id: "n1", name: "Base case" }] })
    renderExplorer()

    await userEvent.click(await screen.findByText("Base case"))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(screen.getByRole("button", { name: /base case/i })).toHaveAttribute("aria-current", "true")
  })

  it("labels a run by its config file", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, runs: [run("j1", "config/test/config.validator.yaml")] })
    renderExplorer()

    expect(await screen.findByText("config.validator.yaml")).toBeInTheDocument()
  })

  it("falls back to the repo name when a run has no config file", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      runs: [
        {
          id: "j1",
          workflow: "https://github.com/PyPSA/pypsa-eur",
          configfile: null,
          status: "COMPLETED",
          created_at: "2026-01-01T00:00:00Z",
        },
      ],
    })
    renderExplorer()

    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })

  it("shows the run's relative creation time as a subtitle", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T00:03:00Z"))
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      runs: [run("j1", "config/test/config.validator.yaml", "2026-01-01T00:00:00Z")],
    })
    renderExplorer()

    expect(await screen.findByText("3 minutes ago")).toBeInTheDocument()
  })

  it("distinguishes two same-label runs by their subtitle", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      runs: [
        run("j1", "config/test/config.validator.yaml", "2020-01-01T00:00:00Z"),
        run("j2", "config/test/config.validator.yaml", "2021-01-01T00:00:00Z"),
      ],
    })
    renderExplorer()

    const labels = await screen.findAllByText("config.validator.yaml")
    expect(labels).toHaveLength(2)
    const [firstSubtitle, secondSubtitle] = labels.map(
      (label) => label.closest('[role="button"]')?.querySelector(".text-2xs")?.textContent,
    )
    expect(firstSubtitle).toBeTruthy()
    expect(firstSubtitle).not.toBe(secondSubtitle)
  })

  it("navigates to the run page on click", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, runs: [run("j1", "config/test/config.validator.yaml")] })
    renderExplorer()

    await userEvent.click(await screen.findByText("config.validator.yaml"))

    expect(path()).toBe("/projects/A/runs/j1")
  })

  it("marks the run row active on its run page", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, runs: [run("j1", "config/test/config.validator.yaml")] })
    renderExplorer("/projects/A/runs/j1")

    const row = await screen.findByRole("button", { name: /config.validator.yaml/i })
    expect(row).toHaveAttribute("aria-current", "true")
  })
})

describe("SidebarExplorer caps", () => {
  it("shows the first 4 runs and a Show all N link that navigates to the overview's runs section", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      runs: [1, 2, 3, 4, 5, 6].map((i) => run(`j${i}`, `config/run${i}.yaml`)),
    })
    renderExplorer()

    await screen.findByText("run1.yaml")
    for (const i of [1, 2, 3, 4]) expect(screen.getByText(`run${i}.yaml`)).toBeInTheDocument()
    for (const i of [5, 6]) expect(screen.queryByText(`run${i}.yaml`)).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Show all 6" }))
    expect(path()).toBe("/projects/A/overview?section=runs")
  })
})

describe("SidebarExplorer filter", () => {
  it("narrows rows across all three categories to case-insensitive matches, highlighted", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      networks: [
        { id: "n1", name: "lv1-scenario" },
        { id: "n2", name: "Base case" },
      ],
      runs: [run("j1", "config/lv1-validator.yaml"), run("j2", "config/other.yaml")],
      reports: [
        {
          id: "r1",
          name: "LV1 summary",
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
        },
        {
          id: "r2",
          name: "Other report",
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
        },
      ],
      sessions: [],
    })
    renderExplorer()

    await screen.findByText("Base case")
    await userEvent.type(screen.getByLabelText("Filter project"), "lv1")

    // The match splits a label's text across a <mark> and its siblings, so a
    // row's own (unhighlighted) title attribute is what asserts on the whole label.
    expect(screen.getByTitle("lv1-scenario")).toBeInTheDocument()
    expect(screen.queryByText("Base case")).not.toBeInTheDocument()
    expect(screen.getByTitle("lv1-validator.yaml")).toBeInTheDocument()
    expect(screen.queryByTitle("other.yaml")).not.toBeInTheDocument()
    expect(screen.getByTitle("LV1 summary")).toBeInTheDocument()
    expect(screen.queryByTitle("Other report")).not.toBeInTheDocument()

    // The match itself is wrapped in a <mark>.
    const marks = document.querySelectorAll("mark")
    expect(marks.length).toBeGreaterThan(0)
    expect([...marks].some((m) => m.textContent?.toLowerCase() === "lv1")).toBe(true)
  })

  it("shows a count of 0 on a category with no match, folded, without touching the stored fold", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [{ id: "n1", name: "lv1-scenario" }],
    })
    renderExplorer()

    await screen.findByText("lv1-scenario")
    await userEvent.type(screen.getByLabelText("Filter project"), "lv1")

    // Runs has no match, so it folds with a count of 0.
    const runsHeading = screen.getByRole("button", { name: /runs/i })
    expect(runsHeading).toHaveAttribute("aria-expanded", "false")
    expect(runsHeading.parentElement).toHaveTextContent("0")
    expect(useWorkspaceLayout.getState().foldedCategories).toEqual([])
  })

  it("clicking a filter-forced-shut heading does not write to the stored fold", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [{ id: "n1", name: "lv1-scenario" }],
    })
    renderExplorer()

    await screen.findByText("lv1-scenario")
    await userEvent.type(screen.getByLabelText("Filter project"), "lv1")

    const runsHeading = screen.getByRole("button", { name: /runs/i })
    expect(runsHeading).toHaveAttribute("aria-expanded", "false")
    await userEvent.click(runsHeading)

    // Still visually folded (the filter still matches nothing) and the store
    // never recorded the click, so clearing the filter leaves Runs open.
    expect(runsHeading).toHaveAttribute("aria-expanded", "false")
    expect(useWorkspaceLayout.getState().foldedCategories).toEqual([])
  })

  it("shows every match uncapped, past EXPLORER_CAP", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      runs: [1, 2, 3, 4, 5, 6].map((i) => run(`j${i}`, `config/run${i}.yaml`)),
    })
    renderExplorer()

    await screen.findByText("run1.yaml")
    await userEvent.type(screen.getByLabelText("Filter project"), "run")

    for (const i of [1, 2, 3, 4, 5, 6]) expect(screen.getByTitle(`run${i}.yaml`)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /show all/i })).not.toBeInTheDocument()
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
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [{ id: "n1", name: "Base case" }],
    })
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

  it("counts pending imports toward the folded Networks category count", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [{ id: "n1", name: "Base case" }] })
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
    await userEvent.click(screen.getByRole("button", { name: /networks/i }))
    // 1 resolved network + 1 pending import.
    expect(screen.getByText("2")).toBeInTheDocument()

    queryClient.getMutationCache().clear()
    queryClient.clear()
  })
})

describe("SidebarExplorer New report button", () => {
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
        ? {
            ...EMPTY_CONTENTS,
            reports: [
              {
                id: "r1",
                name: "New report",
                created_at: "2026-01-01T00:00:00Z",
                updated_at: "2026-01-01T00:00:00Z",
              },
            ],
          }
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
    await waitFor(() =>
      expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["report:r1"]),
    )
    queryClient.clear()
  })
})
