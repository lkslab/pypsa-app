/**
 * ProjectOverview: the bare project route. Pins the key-value block (workflow
 * pin, role), the Recent runs section, the viewer/local-mode chrome gates,
 * and the two header actions.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useNewChatIntent } from "@/features/assistant/new-chat"
import type { RunSummary } from "@/lib/api/client"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { EMPTY_CONTENTS, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import ProjectOverview from "./ProjectOverview"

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
  name_is_default: false,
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
  useTabStore.setState({ projects: {}, activeProjectId: ALPHA })
  useDialogStore.setState({ open: null })
  useNewChatIntent.setState({ projectId: null })
  useWorkspaceLayout.setState({ chat: false })
  fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, EMPTY_CONTENTS)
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

function LocationProbe() {
  const { pathname, search } = useLocation()
  return <div data-testid="path">{pathname + search}</div>
}

function renderOverview(deploymentMode: "local" | "server" = "server") {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={testQueryClient()}>
        <AuthContext.Provider value={{ ...AUTH, deploymentMode }}>
          <ProjectOverview projectId={ALPHA} />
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

    // The rest of the overview (title, empty Recent runs) still renders
    // instead of being stuck behind the failed auxiliary query.
    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("No runs yet")).toBeInTheDocument()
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

  it("offers no changes row or Open changes button", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByText("Changes")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Open changes" })).not.toBeInTheDocument()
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

  it("hides both actions for a viewer", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project({ effective_role: "viewer" }))
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByRole("button", { name: "Import network" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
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

  it("shows no Networks or Reports heading, no Create report, no Launch run", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
    expect(screen.queryByText("Reports")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Create report" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Launch run" })).not.toBeInTheDocument()
  })

  it("navigates a run row to the run page", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, {
      ...EMPTY_CONTENTS,
      runs: [runSummary()],
    })
    render(
      <MemoryRouter initialEntries={[`/projects/${ALPHA}`]}>
        <QueryClientProvider client={testQueryClient()}>
          <AuthContext.Provider value={AUTH}>
            <ProjectOverview projectId={ALPHA} />
            <LocationProbe />
          </AuthContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await userEvent.click(await screen.findByText("a.yaml"))

    expect(screen.getByTestId("path")).toHaveTextContent(`/projects/${ALPHA}/runs/run-1`)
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

  it("renders the first five of seven runs, in delivered order, and no more", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    const runs = Array.from({ length: 7 }, (_, i) =>
      runSummary({ id: `run-${i}`, configfile: `config/${i}.yaml` }),
    )
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, { ...EMPTY_CONTENTS, runs })
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    const rows = await screen.findAllByTitle(/^\d\.yaml$/)
    expect(rows.map((r) => r.getAttribute("title"))).toEqual(["0.yaml", "1.yaml", "2.yaml", "3.yaml", "4.yaml"])
  })

  it("shows a View all action that navigates to the project's runs list", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, { ...EMPTY_CONTENTS, runs: [runSummary()] })
    render(
      <MemoryRouter initialEntries={[`/projects/${ALPHA}`]}>
        <QueryClientProvider client={testQueryClient()}>
          <AuthContext.Provider value={AUTH}>
            <ProjectOverview projectId={ALPHA} />
            <LocationProbe />
          </AuthContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await userEvent.click(await screen.findByRole("button", { name: "View all" }))

    expect(screen.getByTestId("path")).toHaveTextContent(`/runs?project=${ALPHA}`)
  })

  it("hides the View all action when the project has no runs", async () => {
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project())
    renderOverview()

    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.getByText("No runs yet")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "View all" })).not.toBeInTheDocument()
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
})
