/**
 * The project explorer: four always-present categories fed by a project's
 * contents. These tests pin the fixed category set, folding, the ported
 * network/run rows, the missing Files category, and the new chat rows (open,
 * rename, delete, the new-chat plus and its viewer gate).
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, Route, Routes, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { AppShell } from "@/components/shell/AppShell"
import { ProjectAssistantPanel } from "@/features/assistant"
import { WorkspaceFrame } from "@/features/workspace/WorkspaceFrame"
import { ProjectUrlSync } from "@/features/workspace/WorkspaceShell"
import { queryClient } from "@/lib/api/query-client"
import { AuthProvider } from "@/stores/auth-provider"
import { groupsOf, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { EMPTY_CONTENTS, LIST_META, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { SidebarExplorer } from "./SidebarExplorer"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({ children }: { children?: React.ReactNode }) => <div data-testid="panel-group">{children}</div>,
  ResizablePanel: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  ResizableHandle: () => <div data-testid="resize-handle" />,
}))

const PROJECTS = "/api/v1/projects/"
const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const SESSIONS_PATH = "/api/v1/agent/sessions/"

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
  it("renders all four category headings for empty contents", async () => {
    renderExplorer()

    await screen.findByText("Networks")
    expect(screen.getByText("Runs")).toBeInTheDocument()
    expect(screen.getByText("Reports")).toBeInTheDocument()
    expect(screen.getByText("Chats")).toBeInTheDocument()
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

/**
 * Chat rows need a real assistant panel alongside to prove a click actually
 * opens that session, so these run in the panel's own routed-shell harness
 * (AppShell + WorkspaceFrame), with the explorer mounted next to it the way
 * Sidebar.tsx hosts it.
 */
describe("SidebarExplorer chat rows (routed shell)", () => {
  const project = (effective_role: "owner" | "editor" | "viewer" = "owner") => ({
    id: ALPHA,
    name: "Alpha",
    description: null,
    effective_role,
    instance_visible: false,
    is_personal: false,
    via_admin: false,
    path_missing: false,
    created_at: "2025-01-01T00:00:00Z",
    updated_at: "2025-01-01T00:00:00Z",
  })

  const session = (id: string, name: string) => ({
    id,
    name,
    model: null,
    project_id: ALPHA,
    created_at: "2025-01-01T00:00:00Z",
    updated_at: "2025-01-01T00:00:00Z",
  })

  const routes = (sessions: ReturnType<typeof session>[], role: "owner" | "editor" | "viewer" = "owner") => {
    fetchStub.route("/api/v1/version/", { ...VERSION, mode: "server", agent: "ready" })
    fetchStub.route("/api/v1/auth/me", {
      id: "u1",
      username: "alice",
      role: "member",
      status: "active",
      permissions: [],
      created_at: "2025-01-01T00:00:00Z",
    })
    fetchStub.route(PROJECTS, projectList(ALPHA, "Alpha", role))
    fetchStub.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetchStub.route(`/api/v1/projects/${ALPHA}`, project(role))
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, { ...EMPTY_CONTENTS, sessions })
    fetchStub.route(SESSIONS_PATH, sessions)
    for (const s of sessions) fetchStub.route(`/api/v1/agent/sessions/${s.id}/messages`, [], 200)
  }

  // The resizable split is mocked above (see the module-level vi.mock), since
  // its real drag handle is a focusable element that would otherwise steal
  // focus away from the rename input mid-test.
  const renderShell = (path: string) => {
    const Wrapper = wrapper(testQueryClient(), [path])
    return render(
      <Wrapper>
        <AuthProvider>
          <Routes>
            <Route element={<AppShell />}>
              <Route
                path="projects/:projectId/*"
                element={
                  <>
                    <div data-testid="explorer-slot">
                      <SidebarExplorer expanded />
                    </div>
                    <WorkspaceFrame chat={() => <ProjectAssistantPanel projectId={ALPHA} />}>
                      <div>editor area</div>
                    </WorkspaceFrame>
                  </>
                }
              />
            </Route>
          </Routes>
        </AuthProvider>
      </Wrapper>,
    )
  }

  const explorer = () => screen.getByTestId("explorer-slot")

  beforeEach(() => {
    vi.stubGlobal(
      "EventSource",
      class {
        addEventListener() {}
        removeEventListener() {}
        close() {}
      },
    )
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("marks the clicked row and shows that session in the chat panel", async () => {
    routes([session("s1", "Grid capacity"), session("s2", "Cost curve")])
    renderShell(`/projects/${ALPHA}`)

    await waitFor(() => expect(screen.getByTestId("active-session-name").textContent).toBe("Grid capacity"))
    await userEvent.click(within(explorer()).getByText("Cost curve"))

    await waitFor(() => expect(screen.getByTestId("active-session-name").textContent).toBe("Cost curve"))
    expect(within(explorer()).getByRole("button", { name: /cost curve/i })).toHaveAttribute("aria-current", "true")
  })

  it("offers Rename and Delete on a chat row's context menu", async () => {
    routes([session("s1", "Grid capacity")])
    renderShell(`/projects/${ALPHA}`)

    await within(explorer()).findByText("Grid capacity")
    await userEvent.pointer({ keys: "[MouseRight]", target: within(explorer()).getByText("Grid capacity") })

    expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: "Delete" })).toBeInTheDocument()
  })

  it("commits a rename to the chat session's name", async () => {
    routes([session("s1", "Grid capacity")])
    renderShell(`/projects/${ALPHA}`)

    await within(explorer()).findByText("Grid capacity")
    await userEvent.pointer({ keys: "[MouseRight]", target: within(explorer()).getByText("Grid capacity") })
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    const input = await within(explorer()).findByRole("textbox", { name: "Session name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed chat{Enter}")

    await waitFor(() =>
      expect(
        fetchStub.requests.find((r) => r.method === "PATCH" && r.path === "/api/v1/agent/sessions/s1")?.body,
      ).toEqual({ name: "Renamed chat" }),
    )
  })

  it("deletes the chat session", async () => {
    routes([session("s1", "Grid capacity")])
    renderShell(`/projects/${ALPHA}`)

    await within(explorer()).findByText("Grid capacity")
    await userEvent.pointer({ keys: "[MouseRight]", target: within(explorer()).getByText("Grid capacity") })
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    await waitFor(() =>
      expect(
        fetchStub.requests.some((r) => r.method === "DELETE" && r.path === "/api/v1/agent/sessions/s1"),
      ).toBe(true),
    )
  })

  it("opens the empty composer through the Chats plus", async () => {
    routes([session("s1", "Grid capacity")])
    renderShell(`/projects/${ALPHA}`)

    await waitFor(() => expect(screen.getByTestId("active-session-name").textContent).toBe("Grid capacity"))
    await userEvent.click(within(explorer()).getByRole("button", { name: "New chat" }))

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
  })

  it("does not fold the Chats category when the Chats plus is clicked", async () => {
    routes([session("s1", "Grid capacity")])
    renderShell(`/projects/${ALPHA}`)

    await waitFor(() => expect(screen.getByTestId("active-session-name").textContent).toBe("Grid capacity"))
    await userEvent.click(within(explorer()).getByRole("button", { name: "New chat" }))

    expect(useWorkspaceLayout.getState().foldedCategories).toEqual([])
  })

  it("refreshes the Chats list after a session delete invalidates project contents", async () => {
    routes([session("s1", "Grid capacity")])
    // The invalidation this guards against refetches project contents right away
    // (before a test could react and re-stub afterwards), so key the stubbed
    // response itself off whether the delete has already gone out.
    fetchStub.route(`/api/v1/projects/${ALPHA}/contents`, () =>
      fetchStub.requests.some((r) => r.method === "DELETE" && r.path === "/api/v1/agent/sessions/s1")
        ? EMPTY_CONTENTS
        : { ...EMPTY_CONTENTS, sessions: [session("s1", "Grid capacity")] },
    )
    renderShell(`/projects/${ALPHA}`)

    await within(explorer()).findByText("Grid capacity")
    await userEvent.pointer({ keys: "[MouseRight]", target: within(explorer()).getByText("Grid capacity") })
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    await waitFor(() => expect(within(explorer()).queryByText("Grid capacity")).not.toBeInTheDocument())
  })

  it("hides the Chats plus for a viewer", async () => {
    routes([session("s1", "Grid capacity")], "viewer")
    renderShell(`/projects/${ALPHA}`)

    await within(explorer()).findByText("Grid capacity")
    expect(within(explorer()).queryByRole("button", { name: "New chat" })).not.toBeInTheDocument()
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
