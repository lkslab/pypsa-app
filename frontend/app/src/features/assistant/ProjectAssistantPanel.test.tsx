/**
 * The assistant inside a project workspace. What is pinned here is the scoping
 * and the memory. The panel only ever asks for its own project's sessions, a
 * session it starts is filed under that project, and each project remembers the
 * session it was last on.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { AppShell } from "@/components/shell/AppShell"
import { WorkspaceFrame } from "@/features/workspace/WorkspaceFrame"
import { AuthProvider } from "@/stores/auth-provider"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { LIST_META, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import ProjectAssistantPanel from "./ProjectAssistantPanel"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const BETA = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
const ME = "u1"

const SESSIONS_PATH = "/api/v1/agent/sessions/"

const project = (id: string, name: string, effective_role: "owner" | "editor" | "viewer" = "owner") => ({
  id,
  name,
  description: null,
  effective_role,
  instance_visible: false,
  is_personal: false,
  via_admin: false,
  path_missing: false,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
})

const session = (id: string, name: string, project_id: string = ALPHA) => ({
  id,
  name,
  model: null,
  project_id,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
})

let http: FetchStub

beforeEach(() => {
  vi.clearAllMocks()
  useWorkspaceLayout.setState({ activeSessions: {}, chat: true, sidebar: true, sizes: {} })
  useTabStore.setState({ projects: {}, activeProjectId: null })
  http = stubFetch()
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

interface SetupOptions {
  agent?: "unavailable" | "unconfigured" | "ready"
  mode?: "local" | "server"
  sessions?: ReturnType<typeof session>[]
}

const routes = ({ agent = "ready", mode = "server", sessions = [] }: SetupOptions = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode, agent })
  http.route("/api/v1/auth/me", {
    id: ME,
    username: "alice",
    role: "member",
    status: "active",
    permissions: [],
    created_at: "2025-01-01T00:00:00Z",
  })
  http.route("/api/v1/projects/", {
    data: [project(ALPHA, "Alpha"), project(BETA, "Beta")],
    meta: { ...LIST_META, total: 2, count: 2 },
  })
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha"))
  http.route(`/api/v1/projects/${ALPHA}/contents`, { networks: [], reports: [], runs: [], sessions: [] })
  http.route(SESSIONS_PATH, sessions)
  http.route("/api/v1/agent/sessions/s1/messages", [])
  http.route("/api/v1/agent/sessions/s2/messages", [])
}

const renderUi = (ui: React.ReactNode, path = "/") => {
  const Wrapper = wrapper(testQueryClient(), [path])
  return render(
    <Wrapper>
      <AuthProvider>{ui}</AuthProvider>
    </Wrapper>,
  )
}

/** The filter the last session list request carried, parsed. */
const lastSessionFilter = () => {
  const url = http.requests.filter((r) => r.method === "GET" && r.path === SESSIONS_PATH).at(-1)!.url
  const raw = new URL(url).searchParams.get("filter_q")
  return raw ? JSON.parse(raw) : null
}

const projectFacet = (value: string) => ({ type: "in", field: "project", values: [value] })

const TWO = [session("s1", "Grid capacity", ALPHA), session("s2", "Cost curve", ALPHA)]

/** The session the panel header names as open. */
const openSessionName = () => screen.getByTestId("active-session-name").textContent

/** The header block holding the open-session name and its status dot. */
const header = () => screen.getByTestId("active-session-name").parentElement as HTMLElement

const openHistory = async () =>
  userEvent.click(await screen.findByRole("button", { name: "Session history" }))

const pickSession = async (name: string) => {
  await openHistory()
  await userEvent.click(await screen.findByRole("button", { name }))
  await waitFor(() => expect(openSessionName()).toBe(name))
}

describe("ProjectAssistantPanel", () => {
  it("asks only for the project's own sessions and lists them", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("Grid capacity")).toBeInTheDocument()
    await waitFor(() => expect(lastSessionFilter()).toEqual(projectFacet(ALPHA)))
  })

  it("opens the open session's Context tab from the header", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    useTabStore.setState({
      activeProjectId: ALPHA,
      projects: { [ALPHA]: { groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" } },
    })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await userEvent.click(await screen.findByRole("button", { name: "Context" }))

    await waitFor(() =>
      expect(useTabStore.getState().projects[ALPHA].groups[0].entries.map((e) => e.desc)).toEqual([
        { kind: "context", sessionId: "s1" },
      ]),
    )
  })

  it("files a new session under the project it was started from", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    // With no active session both the header and the empty-state CTA read
    // "Start chat" and do the same thing, so either one will do.
    const [startChat] = await screen.findAllByRole("button", { name: "Start chat" })
    await userEvent.click(startChat)

    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "POST" && r.path === SESSIONS_PATH)?.body).toEqual(
        { project_id: ALPHA },
      ),
    )
  })

  it("comes back to the session the reader picked after a remount", async () => {
    routes({ sessions: TWO })
    const first = renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await pickSession("Cost curve")
    first.unmount()
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("remembers a session per project rather than one for all of them", async () => {
    routes({ sessions: TWO })
    const alpha = renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await pickSession("Cost curve")
    alpha.unmount()
    const beta = renderUi(<ProjectAssistantPanel projectId={BETA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    beta.unmount()
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("falls back to the first session when the remembered one is gone", async () => {
    useWorkspaceLayout.setState({ activeSessions: { [ALPHA]: "deleted-elsewhere" } })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
  })

  it("opens the session the new-session button just created", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    http.reply(session("s2", "Cost curve", ALPHA))
    await userEvent.click(screen.getByRole("button", { name: "Start chat" }))

    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("badges a waiting session in the header and the history list", async () => {
    const waiting = {
      ...session("s1", "Grid capacity", ALPHA),
      pending_run: { run_id: "run-1", status: "RUNNING" },
    }
    routes({ sessions: [waiting] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(within(header()).getByRole("img", { name: "Running" })).toBeInTheDocument()

    await openHistory()
    const row = (await screen.findByRole("button", { name: "Grid capacity" })).closest(
      "[role='listitem']",
    ) as HTMLElement
    expect(within(row).getByRole("img", { name: "Running" })).toBeInTheDocument()
  })

  it("shows the start CTA when the project has no sessions", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    // The header keeps its own "Start chat" button too, so both read the same.
    expect(await screen.findAllByRole("button", { name: "Start chat" })).toHaveLength(2)
    await waitFor(() => expect(openSessionName()).toBe("No session"))
  })

  it("falls back to the next session when the active one is deleted", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    await screen.findByRole("button", { name: "Grid capacity" })
    http.route(SESSIONS_PATH, [session("s2", "Cost curve", ALPHA)])
    await userEvent.click(screen.getByRole("button", { name: "Delete Grid capacity" }))

    await userEvent.click(screen.getByRole("button", { name: "Back to chat" }))
    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("hides every new-session control for a viewer", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha", "viewer"))
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()

    await openHistory()
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
  })

  it("carries no chat toggle of its own, the shell header owns it", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await screen.findByRole("button", { name: "Start chat" })
    expect(screen.queryByRole("button", { name: /hide chat/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
  })

  it("asks for a model and key when unconfigured, without fetching sessions", async () => {
    routes({ agent: "unconfigured", mode: "local", sessions: [session("s1", "x", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(
      await screen.findByText(/The assistant needs a model and API key\./),
    ).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Open settings" })).toBeInTheDocument()
    expect(screen.queryByText(/ask your admin/)).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
    expect(http.requests.some((r) => r.path === SESSIONS_PATH)).toBe(false)
  })

  it("adds the instance-wide hint when unconfigured on a server", async () => {
    routes({ agent: "unconfigured", mode: "server" })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(
      await screen.findByText(/Or ask your admin to configure it for the instance\./),
    ).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Open settings" })).toBeInTheDocument()
  })

  it("points at the admin when the instance has no assistant at all", async () => {
    routes({ agent: "unavailable", sessions: [session("s1", "x", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(
      await screen.findByText(
        "The assistant is not configured on this instance. Contact your admin.",
      ),
    ).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Open settings" })).not.toBeInTheDocument()
    expect(http.requests.some((r) => r.path === SESSIONS_PATH)).toBe(false)
  })

  it("shows the header and the wide heading for an empty session when filling", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} fill />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
  })

  it("shows the Start chat CTA and no heading when filling with no sessions", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} fill />)

    expect(await screen.findAllByRole("button", { name: "Start chat" })).toHaveLength(2)
    expect(
      screen.queryByRole("heading", { name: "Where would you like to start?" }),
    ).not.toBeInTheDocument()
  })

  it("keeps the greeting inside the log for an empty session when not filling", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(
      screen.queryByRole("heading", { name: "Where would you like to start?" }),
    ).not.toBeInTheDocument()
    expect(await screen.findByText("Where would you like to start?")).toBeInTheDocument()
  })
})

/**
 * The chat toggle lives in the always-present shell header, so it survives the
 * panel unmounting and can bring the chat back. It only shows on a project
 * workspace route.
 */
describe("shell header chat toggle", () => {
  beforeEach(() => {
    // A tab open so the split state applies and the four cases below keep
    // their clickable toggle rather than the chat filling the empty frame.
    useTabStore.getState().setActiveProject(ALPHA)
    useTabStore.getState().open({ kind: "network", networkId: "n1" })
  })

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
                  <WorkspaceFrame chat={() => <ProjectAssistantPanel projectId={ALPHA} />}>
                    <div>editor area</div>
                  </WorkspaceFrame>
                }
              />
              <Route path="networks" element={<div>networks page</div>} />
            </Route>
          </Routes>
        </AuthProvider>
      </Wrapper>,
    )
  }

  /** Every chat toggle on screen, open or closed state. */
  const toggles = () => screen.queryAllByRole("button", { name: /(hide|show) chat/i })

  it("shows one toggle on a workspace route and it closes the panel", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderShell(`/projects/${ALPHA}`)

    await screen.findByRole("button", { name: "Start chat" })
    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggles()).toHaveLength(1)
    expect(toggle).toHaveAttribute("aria-pressed", "true")

    await userEvent.click(toggle)
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
  })

  it("survives the closed panel and reopens it", async () => {
    useWorkspaceLayout.setState({ chat: false })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderShell(`/projects/${ALPHA}`)

    await screen.findByText("editor area")
    const toggle = await screen.findByRole("button", { name: /show chat/i })
    expect(toggle).toHaveAttribute("aria-pressed", "false")
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()

    await userEvent.click(toggle)
    expect(await screen.findByRole("button", { name: "Start chat" })).toBeInTheDocument()
  })

  it("stays off non-workspace routes", async () => {
    routes()
    renderShell("/networks")

    await screen.findByText("networks page")
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/version/")).toBe(true))
    expect(toggles()).toHaveLength(0)
  })

  it("keeps the toggle and fills the frame with the placeholder when unconfigured", async () => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    routes({ agent: "unconfigured" })
    renderShell(`/projects/${ALPHA}`)

    expect(
      await screen.findByText(/The assistant needs a model and API key\./),
    ).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: /hide chat/i })).toBeInTheDocument()
  })

  it("disables the toggle once the preset tab closes, keeping the chat visible", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderShell(`/projects/${ALPHA}`)

    await screen.findByRole("button", { name: "Start chat" })
    act(() => useTabStore.getState().close("g1", "network:n1"))

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggle).toHaveAttribute("aria-disabled", "true")
    expect(screen.getByRole("button", { name: "Start chat" })).toBeInTheDocument()
  })
})
