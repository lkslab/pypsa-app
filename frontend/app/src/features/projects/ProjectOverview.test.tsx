/**
 * ProjectOverview: the bare project route. Pins the key-value block (workflow
 * pin, changes summary, role), the three content sections mirroring
 * SidebarExplorer's rows, the viewer/local-mode chrome gates, and the three
 * header actions.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, Route, Routes } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useNewChatIntent } from "@/features/assistant/new-chat"
import { ProjectUrlSync } from "@/features/workspace/WorkspaceShell"
import type { RunSummary } from "@/lib/api/client"
import { queryClient } from "@/lib/api/query-client"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"
import { groupsOf, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { EMPTY_CONTENTS, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import ProjectOverview from "./ProjectOverview"

const toastMock = vi.fn()
vi.mock("sonner", () => {
  const toast = Object.assign((...args: unknown[]) => toastMock(...args), {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  })
  return { toast }
})

const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

const runSummary = (overrides: Partial<RunSummary> = {}): RunSummary => ({
  id: "run-1",
  status: "RUNNING",
  kind: "study",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  configfile: "config/a.yaml",
  backend: { id: "b1", name: "local", is_active: true },
  created_at: "2026-01-01T00:00:00Z",
  project_id: ALPHA,
  effective_role: "editor",
  has_config_snapshot: false,
  monitored: false,
  ...overrides,
})

const project = (overrides: Partial<Record<string, unknown>> = {}) => ({
  id: ALPHA,
  name: "Alpha",
  description: "A test project",
  effective_role: "owner" as const,
  instance_visible: false,
  is_personal: false,
  via_admin: false,
  path_missing: false,
  workflow_url: "https://github.com/PyPSA/pypsa-eur",
  workflow_sha: "0123456789abcdef",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  ...overrides,
})

type WorkflowStatus = "absent" | "cloning" | "ready" | "failed"

const workflowStatus = (
  status: WorkflowStatus,
  overrides: Partial<Record<string, unknown>> = {},
) => ({
  status,
  error: null,
  workflow_url: null,
  workflow_sha: null,
  branch: null,
  ...overrides,
})

const READY_WORKFLOW = workflowStatus("ready", {
  workflow_url: "https://github.com/PyPSA/pypsa-eur",
  workflow_sha: "0123456789abcdef",
  branch: "main",
})

let fetchStub: FetchStub

beforeEach(() => {
  fetchStub = stubFetch()
  toastMock.mockClear()
  useTabStore.setState({ projects: {}, activeProjectId: ALPHA })
  useDialogStore.setState({ open: null })
  useNewChatIntent.setState({ projectId: null })
  useWorkspaceLayout.setState({ chat: false, runs: false, paneRuns: {} })
  fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, EMPTY_CONTENTS)
  fetchStub.route(`/api/v1/projects/${ALPHA}/diff`, { body: null }, 404)
  fetchStub.route(`/api/v1/projects/${ALPHA}/workflow`, READY_WORKFLOW)
})

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: false,
  agent: "unavailable",
  agentModels: [],
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

function renderOverview(
  deploymentMode: "local" | "server" = "server",
  section?: "networks" | "runs" | "reports" | null,
) {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={testQueryClient()}>
        <AuthContext.Provider value={{ ...AUTH, deploymentMode }}>
          <ProjectOverview projectId={ALPHA} section={section} />
        </AuthContext.Provider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe("ProjectOverview", () => {
  it("renders the read-only row for a ready workflow: url, branch and short sha, no form", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    expect(await screen.findByRole("heading", { name: "Alpha" })).toBeInTheDocument()
    expect(screen.getByText("A test project")).toBeInTheDocument()
    expect(screen.getByText("https://github.com/PyPSA/pypsa-eur")).toBeInTheDocument()
    expect(screen.getByText("main")).toBeInTheDocument()
    expect(screen.getByText("01234567")).toBeInTheDocument()
    expect(screen.queryByRole("textbox", { name: "Workflow git URL" })).not.toBeInTheDocument()
  })

  it("renders the empty-state form for an absent workflow and posts the clone", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/workflow`, workflowStatus("absent"))
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("No workflow yet. Ask the assistant, or clone a repository.")).toBeInTheDocument()
    const cloneButton = screen.getByRole("button", { name: "Clone" })
    expect(cloneButton).toBeDisabled()

    await userEvent.type(
      screen.getByRole("textbox", { name: "Workflow git URL" }),
      "https://github.com/example/other-workflow",
    )
    await userEvent.type(screen.getByRole("textbox", { name: "Workflow ref, optional" }), "v1.2.3")
    expect(cloneButton).not.toBeDisabled()
    await userEvent.click(cloneButton)

    await waitFor(() => {
      const req = fetchStub.requests.find(
        (r) => r.method === "POST" && r.path === `/api/v1/projects/${ALPHA}/workflow`,
      )
      expect(req?.body).toEqual({ workflow: "https://github.com/example/other-workflow", ref: "v1.2.3" })
    })
  })

  it("shows a spinner and no form while cloning", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/workflow`, workflowStatus("cloning"))
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("Cloning workflow")).toBeInTheDocument()
    expect(screen.queryByRole("textbox", { name: "Workflow git URL" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Clone" })).not.toBeInTheDocument()
  })

  it("shows the error and a Retry button for a failed clone", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(
      `/api/v1/projects/${ALPHA}/workflow`,
      workflowStatus("failed", { error: "repository not found" }),
    )
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("repository not found")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Clone" })).not.toBeInTheDocument()
  })

  it("keeps the attempted url after a clone fails, so Retry is usable", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    let statusCalls = 0
    fetchStub.route(`/api/v1/projects/${ALPHA}/workflow`, (request) => {
      if (request.method === "POST") {
        return { task_id: "t1", status_url: "/api/v1/tasks/t1", message: "queued" }
      }
      statusCalls += 1
      if (statusCalls === 1) return workflowStatus("absent")
      if (statusCalls === 2) return workflowStatus("cloning")
      return workflowStatus("failed", { error: "repository not found" })
    })
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    await userEvent.type(
      screen.getByRole("textbox", { name: "Workflow git URL" }),
      "https://github.com/example/other-workflow",
    )
    await userEvent.click(screen.getByRole("button", { name: "Clone" }))

    expect(await screen.findByText("Cloning workflow")).toBeInTheDocument()

    await vi.advanceTimersByTimeAsync(2000)

    expect(await screen.findByText("repository not found")).toBeInTheDocument()
    const urlInput: HTMLInputElement = screen.getByRole("textbox", { name: "Workflow git URL" })
    expect(urlInput.value).toBe("https://github.com/example/other-workflow")
    expect(screen.getByRole("button", { name: "Retry" })).not.toBeDisabled()

    vi.useRealTimers()
  })

  it("shows plain text and no form for a viewer with no workflow", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project({ effective_role: "viewer" }))
    fetchStub.route(`/api/v1/projects/${ALPHA}/workflow`, workflowStatus("absent"))
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("No workflow yet.")).toBeInTheDocument()
    expect(screen.queryByRole("textbox", { name: "Workflow git URL" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Clone" })).not.toBeInTheDocument()
  })

  it("does not hang on the skeleton when the workflow status fetch fails, and offers a retry", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/workflow`, { detail: "boom" }, 500)
    renderOverview()

    // The rest of the overview (title, empty sections) still renders instead
    // of being stuck behind the failed auxiliary query.
    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("No networks yet")).toBeInTheDocument()
    expect(screen.getByText("Could not load workflow status.")).toBeInTheDocument()

    const before = fetchStub.requests.filter(
      (r) => r.method === "GET" && r.path === `/api/v1/projects/${ALPHA}/workflow`,
    ).length
    await userEvent.click(screen.getByRole("button", { name: "Try again" }))

    await waitFor(() => {
      const after = fetchStub.requests.filter(
        (r) => r.method === "GET" && r.path === `/api/v1/projects/${ALPHA}/workflow`,
      ).length
      expect(after).toBeGreaterThan(before)
    })
  })

  it("hides the changes row when the diff 404s", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/diff`, { body: null }, 404)
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByText("Changes")).not.toBeInTheDocument()
  })

  it("shows the file count and opens the changes tab from a diff with files", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/diff`, {
      base_sha: "abc",
      from_tree: "abc",
      to_tree: "def",
      files: [
        { path: "a.yaml", status: "modified", additions: 1, deletions: 1 },
        { path: "b.yaml", status: "added", additions: 3, deletions: 0 },
        { path: "c.yaml", status: "deleted", additions: 0, deletions: 5 },
      ],
    })
    renderOverview()

    expect(await screen.findByText("3 files changed")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Open changes" }))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["changes"])
  })

  it("renames the project when an owner edits the title and presses Enter", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await userEvent.click(await screen.findByRole("button", { name: "Rename project Alpha" }))
    const input = await screen.findByRole("textbox", { name: "Project name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed project{Enter}")

    await waitFor(() =>
      expect(
        fetchStub.requests.find((r) => r.method === "PATCH" && r.path === `/api/v1/projects/${ALPHA}`)
          ?.body,
      ).toEqual({ name: "Renamed project" }),
    )
  })

  it("sends nothing when Escape cancels a title edit", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await userEvent.click(await screen.findByRole("button", { name: "Rename project Alpha" }))
    const input = await screen.findByRole("textbox", { name: "Project name" })
    await userEvent.type(input, "Never mind")
    await userEvent.keyboard("{Escape}")

    await screen.findByRole("button", { name: "Rename project Alpha" })
    expect(fetchStub.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("sends nothing when the committed value is whitespace-only", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await userEvent.click(await screen.findByRole("button", { name: "Rename project Alpha" }))
    const input = await screen.findByRole("textbox", { name: "Project name" })
    await userEvent.clear(input)
    await userEvent.type(input, "   {Enter}")

    await screen.findByRole("button", { name: "Rename project Alpha" })
    expect(fetchStub.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("sends nothing when the committed value trims to the unchanged name", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await userEvent.click(await screen.findByRole("button", { name: "Rename project Alpha" }))
    const input = await screen.findByRole("textbox", { name: "Project name" })
    await userEvent.clear(input)
    await userEvent.type(input, "  Alpha  {Enter}")

    await screen.findByRole("button", { name: "Rename project Alpha" })
    expect(fetchStub.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("commits a rename on blur, not just Enter", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await userEvent.click(await screen.findByRole("button", { name: "Rename project Alpha" }))
    const input = await screen.findByRole("textbox", { name: "Project name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed via blur")
    await userEvent.click(screen.getByText("A test project"))

    await waitFor(() =>
      expect(
        fetchStub.requests.find((r) => r.method === "PATCH" && r.path === `/api/v1/projects/${ALPHA}`)
          ?.body,
      ).toEqual({ name: "Renamed via blur" }),
    )
  })

  it("shows a hint and no rename control for a personal project", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project({ is_personal: true }))
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByRole("button", { name: "Alpha" })).not.toBeInTheDocument()
    await userEvent.hover(screen.getByText("Alpha"))
    expect(
      await screen.findByText('A personal project is always named "Personal" and cannot be renamed'),
    ).toBeInTheDocument()
  })

  it("shows the title as plain text for a non-owner", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project({ effective_role: "editor" }))
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByRole("button", { name: "Alpha" })).not.toBeInTheDocument()
  })

  it("hides all three actions for a viewer", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project({ effective_role: "viewer" }))
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByRole("button", { name: "Import network" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Launch run" })).not.toBeInTheDocument()
  })

  it("hides the Role row in local mode", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview("local")

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByText("Role")).not.toBeInTheDocument()
  })

  it("shows the Role row outside local mode", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview("server")

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("Role")).toBeInTheDocument()
    expect(screen.getByText("Owner")).toBeInTheDocument()
  })

  it("opens a network row as a tab and marks it current", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, {
      ...EMPTY_CONTENTS,
      networks: [{ id: "n1", name: "Base case" }],
    })
    renderOverview()

    await userEvent.click(await screen.findByText("Base case"))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(screen.getByRole("button", { name: /base case/i })).toHaveAttribute("aria-current", "true")
  })

  it("opens a run row in the runs pane instead of navigating", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, {
      ...EMPTY_CONTENTS,
      runs: [runSummary()],
    })
    renderOverview()

    await userEvent.click(await screen.findByText("a.yaml"))

    expect(useWorkspaceLayout.getState().paneRuns[ALPHA]?.active).toBe("run-1")
    expect(useWorkspaceLayout.getState().runs).toBe(true)
    // Still on the overview, nothing navigated away.
    expect(await screen.findByRole("heading", { name: "Alpha" })).toBeInTheDocument()
  })

  it("shows the run's relative creation time as a subtitle", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T00:03:00Z"))
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, {
      ...EMPTY_CONTENTS,
      runs: [runSummary({ created_at: "2026-01-01T00:00:00Z" })],
    })
    renderOverview()

    expect(await screen.findByText("3 minutes ago")).toBeInTheDocument()
    vi.useRealTimers()
  })

  it("marks the run row active once its pane tab is the one showing", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, {
      ...EMPTY_CONTENTS,
      runs: [runSummary()],
    })
    useWorkspaceLayout.setState({
      runs: true,
      paneRuns: { [ALPHA]: { active: "run-1", opened: ["run-1"], dismissed: [] } },
    })
    renderOverview()

    const row = await screen.findByRole("button", { name: /a\.yaml/i })
    expect(row).toHaveAttribute("aria-current", "true")
  })

  it("fires the not-implemented toast for Launch run", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await userEvent.click(await screen.findByRole("button", { name: "Launch run" }))

    expect(toastMock).toHaveBeenCalledWith("Not implemented yet. Ask the assistant to launch a run.")
  })

  it("puts uploadNetwork with the project id in the dialog store for Import network", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await userEvent.click(await screen.findByRole("button", { name: "Import network" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: ALPHA })
  })

  it("sets the new-chat intent and shows the chat panel for Start chat", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await userEvent.click(await screen.findByRole("button", { name: "Start chat" }))

    expect(useNewChatIntent.getState().projectId).toBe(ALPHA)
    expect(useWorkspaceLayout.getState().chat).toBe(true)
  })

  it("shows ErrorState with a retry instead of a forever skeleton when the project 500s", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, { detail: "boom" }, 500)
    renderOverview()

    expect(await screen.findByText(/could not load/i)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /try again/i })).toBeInTheDocument()
    expect(screen.queryByRole("heading", { name: "Alpha" })).not.toBeInTheDocument()
  })

  it("shows Create report for an editor", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    expect(await screen.findByRole("button", { name: "Create report" })).toBeInTheDocument()
  })

  it("scrolls the addressed section into view once loaded", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    const scrollIntoView = vi.spyOn(HTMLElement.prototype, "scrollIntoView")
    renderOverview("server", "runs")

    await screen.findByRole("heading", { name: "Alpha" })
    expect(scrollIntoView).toHaveBeenCalled()
    expect(document.getElementById("overview-runs")).toBe(scrollIntoView.mock.contexts[0])
  })

  it("does not scroll when no section is addressed", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    const scrollIntoView = vi.spyOn(HTMLElement.prototype, "scrollIntoView")
    renderOverview("server", null)

    await screen.findByRole("heading", { name: "Alpha" })
    expect(scrollIntoView).not.toHaveBeenCalled()
  })

  it("hides Create report for a viewer", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project({ effective_role: "viewer" }))
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByRole("button", { name: "Create report" })).not.toBeInTheDocument()
  })

  it("shows Create report for an editor even with an empty reports list", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, EMPTY_CONTENTS)
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("No reports yet")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Create report" })).toBeInTheDocument()
  })

  // createProjectReport invalidates through the app's own singleton query
  // client (lib/api/query-client.ts), not a hook-scoped one, so only this test
  // mounts against that same client rather than the isolated testQueryClient()
  // renderOverview otherwise uses. `open(desc)`'s membership check reads
  // whatever contents the click's own render closed over, so a brand-new
  // report is a "stranger" at click time and `open` navigates to its URL
  // instead of opening a tab directly; ProjectUrlSync (mounted the same way
  // WorkspaceShell mounts it in the real app) is what settles that URL into a
  // tab once the invalidated contents refetch confirms membership, so it has
  // to be mounted here too for the click to end in a tab.
  it("creates a report on click and opens it as a tab", async () => {
    queryClient.clear()
    // The file's own beforeEach never sets an active project, but reset
    // explicitly so this test does not depend on suite order: ProjectUrlSync's
    // mount effect must run its setActiveProject reducer fresh to seed the
    // tab slice, the way landing on a project does in the real app.
    useTabStore.setState({ projects: {}, activeProjectId: null })
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(
      `/api/v1/reports/`,
      {
        id: "r1",
        name: "New report",
        markdown: "",
        project_id: ALPHA,
        effective_role: "owner",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, () =>
      fetchStub.requests.some((r) => r.method === "POST" && r.path === "/api/v1/reports/")
        ? { ...EMPTY_CONTENTS, reports: [{ id: "r1", name: "New report" }] }
        : EMPTY_CONTENTS,
    )

    render(
      <MemoryRouter initialEntries={[`/projects/${ALPHA}`]}>
        <QueryClientProvider client={queryClient}>
          <AuthContext.Provider value={AUTH}>
            <Routes>
              <Route
                path="/projects/:projectId/*"
                element={
                  <>
                    <ProjectOverview projectId={ALPHA} />
                    <ProjectUrlSync />
                  </>
                }
              />
            </Routes>
          </AuthContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await userEvent.click(await screen.findByRole("button", { name: "Create report" }))

    await waitFor(() => {
      const req = fetchStub.requests.find((r) => r.method === "POST" && r.path === "/api/v1/reports/")
      expect(req?.body).toEqual({ name: "New report", project_id: ALPHA, markdown: "" })
    })
    await waitFor(() =>
      expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["report:r1"]),
    )
    queryClient.clear()
  })
})
