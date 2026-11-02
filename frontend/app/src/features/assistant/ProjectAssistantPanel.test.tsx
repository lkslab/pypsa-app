/**
 * The assistant inside a project workspace. What is pinned here is the scoping
 * and the memory. The panel only ever asks for its own project's sessions, a
 * session it starts is filed under that project, and each project remembers the
 * session it was last on.
 */
import { act, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { AppDialogs } from "@/shell"
import { AuthProvider } from "@/stores/auth-provider"
import { useDialogStore } from "@/stores/dialogs"
import { useFirstChatHandoff } from "@/stores/first-chat-handoff"
import { DEFAULT_FRAME, useTabStore } from "@/workspace"
import { useActiveSessions } from "./sessions"
import { LIST_META, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { components } from "@/lib/api/schema"
import { requestNewChat, useNewChatIntent } from "./new-chat"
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
  via_admin: false,
  path_missing: false,
  name_is_default: false,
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

type AgentSessionView = components["schemas"]["AgentSessionView"]

/** The view the session's own route answers: the list item plus the fields only the view carries. */
const view = (s: ReturnType<typeof session>, over: Partial<AgentSessionView> = {}): AgentSessionView => ({
  ...s,
  seq: "0",
  monitors: [],
  messages: [],
  ...over,
})

const viewPath = (id: string) => `/api/v1/agent/sessions/${id}`

let http: FetchStub

beforeEach(() => {
  vi.clearAllMocks()
  useActiveSessions.setState({ activeSessions: {} })
  useTabStore.setState({ projects: {}, activeProjectId: null, frame: { ...DEFAULT_FRAME } })
  useNewChatIntent.setState({ projectId: null })
  useFirstChatHandoff.setState({ handoff: null })
  useDialogStore.setState({ open: null })
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

interface SetupOptions {
  agent?: "unconfigured" | "ready"
  mode?: "local" | "server"
  sessions?: ReturnType<typeof session>[]
  role?: "admin" | "member"
}

const routes = ({
  agent = "ready",
  mode = "server",
  sessions = [],
  role = "member",
}: SetupOptions = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode, agent })
  http.route("/api/v1/auth/me", {
    id: ME,
    username: "alice",
    role,
    status: "active",
    created_at: "2025-01-01T00:00:00Z",
  })
  http.route("/api/v1/projects/", {
    data: [project(ALPHA, "Alpha"), project(BETA, "Beta")],
    meta: { ...LIST_META, total: 2, count: 2 },
  })
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha"))
  http.route(`/api/v1/projects/${ALPHA}/contents`, { reports: [], runs: [], sessions: [] })
  http.route(`/api/v1/projects/${ALPHA}/networks`, { data: [] })
  http.route(`/api/v1/projects/${BETA}/networks`, { data: [] })
  http.route(SESSIONS_PATH, sessions)
  // Every session the panel may open answers its view; the listed ones override the defaults.
  for (const s of [session("s1", "Grid capacity"), session("s2", "Cost curve"), session("s9", "New session"), ...sessions]) {
    http.route(viewPath(s.id), view(s), 200)
  }
}

const renderUi = (ui: React.ReactNode, path = "/") => {
  const Wrapper = wrapper(testQueryClient(), [path])
  return render(
    <Wrapper>
      <AuthProvider>
        {ui}
        <AppDialogs />
      </AuthProvider>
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

/** The history popover's trigger button, carrying the title text and aria-expanded. */
const historyTrigger = () => screen.getByTestId("active-session-name").closest("button") as HTMLButtonElement

/** Open the chat-history popover from the header trigger. */
const openHistory = async () => userEvent.click(historyTrigger())

/** Open the header's Chat menu (Rename/Delete for the active session). */
const openChatMenu = async () =>
  userEvent.click(await screen.findByRole("button", { name: "Chat menu" }))

/** Open a history row's own overflow menu (Rename/Delete for that row). */
const openRowMenu = async (name: string) =>
  userEvent.click(await screen.findByRole("button", { name: `Actions for ${name}` }))

describe("ProjectAssistantPanel", () => {
  it("asks only for the project's own sessions and lists them", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("Grid capacity")).toBeInTheDocument()
    await waitFor(() => expect(lastSessionFilter()).toEqual(projectFacet(ALPHA)))
  })

  it("shows the new-chat composer, not an eager session, when the project has none", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "New chat" })).toBeInTheDocument()
    await waitFor(() => expect(openSessionName()).toBe("No chats"))
  })

  it("creates the session on the first message send, then clears the composer", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    const box = await screen.findByPlaceholderText(/ask/i)
    http.reply(session("s1", "New session", ALPHA))
    await userEvent.type(box, "Hello there")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "POST" && r.path === SESSIONS_PATH)?.body,
      ).toEqual({ project_id: ALPHA }),
    )
    // The create landed, so the hero composer empties. The created session then
    // opens through the shared session cache the app invalidates on create.
    await waitFor(() => expect(box).toHaveValue(""))
  })

  it("holds the first new-chat message for the created session, never the old one", async () => {
    routes({ sessions: TWO })
    // A client under the test's control, so the list refetch that createAgentSession
    // drives off the app's module-level singleton in production can be stood in for.
    const client = testQueryClient()
    const Wrapper = wrapper(client, ["/"])
    render(
      <Wrapper>
        <AuthProvider>
          <ProjectAssistantPanel projectId={ALPHA} />
        </AuthProvider>
      </Wrapper>,
    )
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await userEvent.click(screen.getByRole("button", { name: "New chat" }))
    const box = await screen.findByPlaceholderText(/ask/i)
    http.reply(session("s9", "New session", ALPHA))
    await userEvent.type(box, "Into the new one")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === SESSIONS_PATH)).toBe(true),
    )
    // Before the new session lands, the stale list must not dock the message onto
    // the old session.
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(
      http.requests.some(
        (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/messages",
      ),
    ).toBe(false)

    // Once the created session lands, it opens and takes the first message.
    http.route(SESSIONS_PATH, [session("s9", "New session", ALPHA), ...TWO])
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["agent-sessions"] })
    })
    await waitFor(() => expect(openSessionName()).toBe("New session"))
    await waitFor(() =>
      expect(
        http.requests.find(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
        )?.body,
      ).toEqual({ content: "Into the new one", skill: null }),
    )
  })

  it("swaps to the new-chat composer when New chat is clicked with a session open", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await userEvent.click(screen.getByRole("button", { name: "New chat" }))

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(openSessionName()).toBe("New chat")
  })

  it("has no history button or view, since the panel no longer owns one", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(screen.queryByRole("button", { name: "Session history" })).not.toBeInTheDocument()
    expect(screen.queryByLabelText("Search sessions")).not.toBeInTheDocument()
  })

  it("remembers a session per project rather than one for all of them, across a remount", async () => {
    routes({ sessions: TWO })
    useActiveSessions.setState({ activeSessions: { [ALPHA]: "s2" } })
    const alpha = renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
    alpha.unmount()

    const beta = renderUi(<ProjectAssistantPanel projectId={BETA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    beta.unmount()

    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("keeps a session's unsent draft across picking another session and back", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "Unsent thought")

    await openHistory()
    await userEvent.click(await screen.findByText("Cost curve"))
    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("")

    await openHistory()
    await userEvent.click(await screen.findByText("Grid capacity"))
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Unsent thought")
  })

  it("falls back to the first session when the remembered one is gone", async () => {
    useActiveSessions.setState({ activeSessions: { [ALPHA]: "deleted-elsewhere" } })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
  })

  it("writes the resolved latest session back to the layout store's pointer", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    await waitFor(() => expect(useActiveSessions.getState().activeSessions[ALPHA]).toBe("s1"))
  })

  it("badges a session with a run monitor by its status", async () => {
    // The header reads monitors off the open session's stream-patched view, never the list item,
    // so the badge tracks a monitor arming or settling mid-turn though the list is never reinvalidated.
    const waiting = view(session("s1", "Grid capacity", ALPHA), {
      monitors: [
        {
          id: "mon-1",
          kind: "run",
          subject_id: "run-1",
          name: "cfg.yaml",
          state: "armed",
          started_at: "2025-01-01T00:00:00Z",
          run_status: "RUNNING",
        },
      ],
    })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), waiting, 200)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(await screen.findByRole("img", { name: "Running" })).toBeInTheDocument()
  })

  it("falls back to the waiting spinner for a run monitor with no run_status", async () => {
    // The run row a monitor joins against can be gone (outer join), leaving
    // run_status null even for a kind: "run" monitor. Must not crash trying
    // to look the dot's glyph up by a null status.
    const waiting = view(session("s1", "Grid capacity", ALPHA), {
      monitors: [
        {
          id: "mon-1",
          kind: "run",
          subject_id: "run-1",
          name: "cfg.yaml",
          state: "armed",
          started_at: "2025-01-01T00:00:00Z",
          run_status: null,
        },
      ],
    })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), waiting, 200)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(await screen.findByRole("img", { name: "Waiting" })).toBeInTheDocument()
  })

  it("shows the waiting spinner for a session with only a clone monitor armed", async () => {
    const waiting = view(session("s1", "Grid capacity", ALPHA), {
      monitors: [
        {
          id: "mon-2",
          kind: "clone",
          subject_id: "proj-1",
          name: "Import network",
          state: "armed",
          started_at: "2025-01-01T00:00:00Z",
          run_status: null,
        },
      ],
    })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), waiting, 200)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(await screen.findByRole("img", { name: "Waiting" })).toBeInTheDocument()
  })

  it("names the header from the session detail's own name, ahead of the list item", async () => {
    // The assistant assigns a session's real title after the first turn ends,
    // which invalidates only the detail key (keys.agentSession), never the
    // list - so the header must read the name from the same detail query, not
    // fall back to whatever the list item happens to carry.
    routes({ sessions: [session("s1", "New chat", ALPHA)] })
    http.route(viewPath("s1"), view(session("s1", "Grid capacity", ALPHA)), 200)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
  })

  it("offers Chat menu's Rename and Delete only while a session is open", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await screen.findByRole("heading", { name: "Where would you like to start?" })
    expect(screen.queryByRole("button", { name: "Chat menu" })).not.toBeInTheDocument()
  })

  it("opens Rename and Delete from Chat menu when a session is open", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openChatMenu()
    expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: "Delete" })).toBeInTheDocument()
  })

  it("commits a rename to the open session through Chat menu", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openChatMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    const input = await screen.findByRole("textbox", { name: "Session name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed session{Enter}")

    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "PATCH" && r.path === "/api/v1/agent/sessions/s1")
          ?.body,
      ).toEqual({ name: "Renamed session" }),
    )
  })

  it("leaves the name alone when Escape cancels a rename", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openChatMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    const input = await screen.findByRole("textbox", { name: "Session name" })
    await userEvent.type(input, "Never mind")
    await userEvent.keyboard("{Escape}")

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("Chat menu Delete opens the confirm, and confirming falls back to the remaining session", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    http.route(SESSIONS_PATH, [session("s2", "Cost curve", ALPHA)])
    await openChatMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    expect(await screen.findByText("Delete chat?")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Delete chat" }))

    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "DELETE" && r.path === "/api/v1/agent/sessions/s1"),
      ).toBe(true),
    )
    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("a row's Actions menu renames that row's session without changing the active one", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    await openRowMenu("Cost curve")
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    const input = await screen.findByRole("textbox", { name: "Session name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed row{Enter}")

    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "PATCH" && r.path === "/api/v1/agent/sessions/s2")
          ?.body,
      ).toEqual({ name: "Renamed row" }),
    )
    expect(openSessionName()).toBe("Grid capacity")
  })

  it("a row's Actions menu offers Delete, opening the shared confirm for that row", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    await openRowMenu("Cost curve")
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    expect(await screen.findByText("Delete chat?")).toBeInTheDocument()
    expect(screen.getByText(/Cost curve/)).toBeInTheDocument()
    expect(screen.queryByRole("listbox", { name: "Chats" })).not.toBeInTheDocument()
  })

  it("hides New chat, Chat menu and row actions for a viewer, who can still open and pick from history", async () => {
    routes({ sessions: TWO })
    http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha", "viewer"))
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Chat menu" })).not.toBeInTheDocument()

    await openHistory()
    expect(screen.queryByRole("button", { name: /^Actions for/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("option", { name: /Cost curve/ }))
    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("opens the empty new-chat composer when requestNewChat targets this project", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    act(() => requestNewChat(ALPHA))

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(openSessionName()).toBe("New chat")
  })

  it("ignores a new-chat request meant for a different project", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    act(() => requestNewChat(BETA))

    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(openSessionName()).toBe("Grid capacity")
  })

  it("adopts a first-chat handoff matching its own project on mount, sends the pending message, then clears it", async () => {
    routes({ sessions: [session("s9", "New session", ALPHA)] })
    useFirstChatHandoff.setState({
      handoff: { projectId: ALPHA, sessionId: "s9", message: { content: "Kick things off", skill: null } },
    })

    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("New session"))
    await waitFor(() =>
      expect(
        http.requests.find(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
        )?.body,
      ).toEqual({ content: "Kick things off", skill: null }),
    )
    expect(useFirstChatHandoff.getState().handoff).toBeNull()
  })

  it("ignores a first-chat handoff meant for a different project", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    useFirstChatHandoff.setState({
      handoff: { projectId: BETA, sessionId: "s9", message: { content: "Kick things off", skill: null } },
    })

    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(useFirstChatHandoff.getState().handoff).toEqual({
      projectId: BETA,
      sessionId: "s9",
      message: { content: "Kick things off", skill: null },
    })
  })

  it("carries no chat toggle of its own, the shell header owns it", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await screen.findByRole("button", { name: "New chat" })
    expect(screen.queryByRole("button", { name: /hide chat/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
  })

  it("renders the unconfigured gate through Empty for a local-mode user with no sessions, opening Settings", async () => {
    routes({ agent: "unconfigured", mode: "local" })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("Configure a model")).toBeInTheDocument()
    expect(screen.queryByText("Assistant not configured")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Manage models" }))
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: "assistant-model" })
  })

  it("keeps an existing session readable with a disabled composer when unconfigured", async () => {
    routes({
      agent: "unconfigured",
      mode: "server",
      role: "admin",
      sessions: [session("s1", "Grid capacity", ALPHA)],
    })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("Grid capacity")).toBeInTheDocument()
    expect(screen.queryByText("Configure a model")).not.toBeInTheDocument()
    const composer = await screen.findByPlaceholderText("No working model yet")
    expect(composer).toBeDisabled()
    expect(screen.getByRole("link", { name: "Manage models" })).toHaveAttribute("href", "/admin/models")
  })

  it("shows the same gate, linked to Admin > Models, for a server admin", async () => {
    routes({ agent: "unconfigured", mode: "server", role: "admin" })
    renderUi(
      <>
        <ProjectAssistantPanel projectId={ALPHA} />
        <Routes>
          <Route path="/admin/models" element={<div>ADMIN MODELS PAGE</div>} />
        </Routes>
      </>,
    )

    expect(await screen.findByText("Configure a model")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Manage models" }))
    expect(await screen.findByText("ADMIN MODELS PAGE")).toBeInTheDocument()
  })

  it("shows an unlinked gate for a member on a server", async () => {
    routes({ agent: "unconfigured", mode: "server" })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("Assistant not configured")).toBeInTheDocument()
    expect(screen.getByText("Ask your admin to enable a model.")).toBeInTheDocument()
    expect(screen.queryByRole("button")).not.toBeInTheDocument()
  })

  it("shows the new-chat heading in the wide pane when the project has no sessions", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} fill />)

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
  })

  it("shows no hero heading once a session is open", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} fill />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    await screen.findByPlaceholderText(/ask/i)
    expect(
      screen.queryByRole("heading", { name: "Where would you like to start?" }),
    ).not.toBeInTheDocument()
  })
})
