/**
 * The project explorer: three always-present categories fed by a project's
 * contents. These tests pin the fixed category set, folding, the ported
 * network/run rows, and the missing Files category.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, Route, Routes, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import { ProjectUrlSync } from "@/features/workspace/WorkspaceShell"
import { queryClient } from "@/lib/api/query-client"
import { useDialogStore } from "@/stores/dialogs"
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

let fetchStub: FetchStub

beforeEach(() => {
  fetchStub = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "A" })
  useDialogStore.setState({ open: null })
  useWorkspaceLayout.setState({ foldedCategories: [], activeSessions: {} })
  fetchStub.route(PROJECTS, projectList("A", "Alpha"))
  fetchStub.route("/api/v1/projects/A/contents", EMPTY_CONTENTS)
})

function Probe() {
  const { pathname } = useLocation()
  return <div data-testid="path">{pathname}</div>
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
})

describe("SidebarExplorer rows", () => {
  it("opens a network row as a tab and marks it active", async () => {
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [{ id: "n1", name: "Base case" }] })
    renderExplorer()

    await userEvent.click(await screen.findByText("Base case"))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(screen.getByRole("button", { name: /base case/i })).toHaveAttribute("aria-current", "true")
  })

  it("labels a run by its config file, opens it as a tab and marks it active", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      runs: [
        {
          id: "j1",
          workflow: "https://github.com/PyPSA/pypsa-eur",
          configfile: "config/test/config.validator.yaml",
          status: "RUNNING",
        },
      ],
    })
    renderExplorer()

    await userEvent.click(await screen.findByText("config.validator.yaml"))

    expect(screen.getByRole("button", { name: /config\.validator\.yaml/ })).toHaveAttribute(
      "aria-current",
      "true",
    )
  })

  it("falls back to the repo name when a run has no config file", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      runs: [{ id: "j1", workflow: "https://github.com/PyPSA/pypsa-eur", configfile: null, status: "COMPLETED" }],
    })
    renderExplorer()

    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })
})

describe("SidebarExplorer network row actions", () => {
  it("offers Rename to an editor and raises the request without opening the tab", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [{ id: "n1", name: "Base case" }] })
    renderExplorer()

    await userEvent.click(await screen.findByRole("button", { name: "Actions for Base case" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "renameNetwork", id: "n1", name: "Base case" })
    expect(groupsOf(useTabStore.getState())[0]?.entries ?? []).toEqual([])
  })

  it("hides row actions from a viewer", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    fetchStub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, networks: [{ id: "n1", name: "Base case" }] })
    renderExplorer()

    await screen.findByText("Base case")
    expect(screen.queryByRole("button", { name: "Actions for Base case" })).not.toBeInTheDocument()
  })
})

describe("SidebarExplorer Import network button", () => {
  it("shows Import network on the Networks heading for an editor and raises the dialog for this project", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    renderExplorer()

    await userEvent.click(await screen.findByRole("button", { name: "Import network" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: "A" })
    // The plus never toggles the fold, and nothing navigated.
    expect(useWorkspaceLayout.getState().foldedCategories).toEqual([])
    expect(path()).toBe("/projects/A")
  })

  it("hides Import network from a viewer", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    renderExplorer()

    await screen.findByText("Networks")
    expect(screen.queryByRole("button", { name: "Import network" })).not.toBeInTheDocument()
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
        ? { ...EMPTY_CONTENTS, reports: [{ id: "r1", name: "New report" }] }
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
