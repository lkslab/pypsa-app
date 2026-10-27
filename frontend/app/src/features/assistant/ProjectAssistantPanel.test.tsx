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
import { AppDialogs } from "@/components/shell/AppDialogs"
import { AppShell } from "@/components/shell/AppShell"
import { WorkspaceFrame } from "@/features/workspace/WorkspaceFrame"
import { AuthProvider } from "@/stores/auth-provider"
import { useDialogStore } from "@/stores/dialogs"
import { useFirstChatHandoff } from "@/stores/first-chat-handoff"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { LIST_META, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { requestChatMessage, useChatMessageIntent } from "./chat-intents"
import { requestNewChat, useNewChatIntent } from "./new-chat"
import ProjectAssistantPanel from "./ProjectAssistantPanel"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

// The breakpoint, flippable per test: the shell header (and its chat toggle)
// exists in a workspace below md only.
const mobileFlag = vi.hoisted(() => {
  let value = false
  const listeners = new Set<() => void>()
  return {
    get: () => value,
    set: (v: boolean) => {
      value = v
      listeners.forEach((l) => l())
    },
    subscribe: (l: () => void) => {
      listeners.add(l)
      return () => listeners.delete(l)
    },
  }
})

vi.mock("@/hooks/use-mobile", async () => {
  const { useSyncExternalStore } = await import("react")
  return {
    useIsMobile: () => useSyncExternalStore(mobileFlag.subscribe, mobileFlag.get),
    isMobileViewport: () => mobileFlag.get(),
  }
})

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

let http: FetchStub

beforeEach(() => {
  vi.clearAllMocks()
  mobileFlag.set(false)
  useWorkspaceLayout.setState({ activeSessions: {}, chat: true, sidebar: true, sizes: {} })
  useTabStore.setState({ projects: {}, activeProjectId: null })
  useNewChatIntent.setState({ projectId: null })
  useChatMessageIntent.setState({ intent: null })
  useFirstChatHandoff.setState({ handoff: null })
  useDialogStore.setState({ open: null })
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
  agent?: "unconfigured" | "ready"
  mode?: "local" | "server"
  sessions?: ReturnType<typeof session>[]
  permissions?: string[]
}

const routes = ({
  agent = "ready",
  mode = "server",
  sessions = [],
  permissions = [],
}: SetupOptions = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode, agent })
  http.route("/api/v1/auth/me", {
    id: ME,
    username: "alice",
    role: "member",
    status: "active",
    permissions,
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
  http.route("/api/v1/agent/sessions/s1/messages", [])
  http.route("/api/v1/agent/sessions/s2/messages", [])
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
    http.route("/api/v1/agent/sessions/s9/messages", [])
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
      ).toEqual({ content: "Into the new one" }),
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
    useWorkspaceLayout.setState({ activeSessions: { [ALPHA]: "s2" } })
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
    useWorkspaceLayout.setState({ activeSessions: { [ALPHA]: "deleted-elsewhere" } })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
  })

  it("writes the resolved latest session back to the layout store's pointer", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    await waitFor(() => expect(useWorkspaceLayout.getState().activeSessions[ALPHA]).toBe("s1"))
  })

  it("badges a session with a run monitor by its status", async () => {
    // The header reads monitors off the active session's own detail (the same
    // query ChatPane polls), never the list item, so the badge tracks a
    // monitor arming or settling mid-turn even though the list is never
    // reinvalidated for that.
    const waiting = {
      ...session("s1", "Grid capacity", ALPHA),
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
    }
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route("/api/v1/agent/sessions/s1", waiting, 200)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(await screen.findByRole("img", { name: "Running" })).toBeInTheDocument()
  })

  it("falls back to the waiting spinner for a run monitor with no run_status", async () => {
    // The run row a monitor joins against can be gone (outer join), leaving
    // run_status null even for a kind: "run" monitor. Must not crash trying
    // to look the dot's glyph up by a null status.
    const waiting = {
      ...session("s1", "Grid capacity", ALPHA),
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
    }
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route("/api/v1/agent/sessions/s1", waiting, 200)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(await screen.findByRole("img", { name: "Waiting" })).toBeInTheDocument()
  })

  it("shows the waiting spinner for a session with only a task monitor armed", async () => {
    const waiting = {
      ...session("s1", "Grid capacity", ALPHA),
      monitors: [
        {
          id: "mon-2",
          kind: "task",
          subject_id: "task-1",
          name: "Import network",
          state: "armed",
          started_at: "2025-01-01T00:00:00Z",
          run_status: null,
        },
      ],
    }
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route("/api/v1/agent/sessions/s1", waiting, 200)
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
    http.route("/api/v1/agent/sessions/s1", session("s1", "Grid capacity", ALPHA), 200)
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
    http.route("/api/v1/agent/sessions/s9/messages", [])
    useFirstChatHandoff.setState({
      handoff: { projectId: ALPHA, sessionId: "s9", message: { content: "Kick things off" } },
    })

    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("New session"))
    await waitFor(() =>
      expect(
        http.requests.find(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
        )?.body,
      ).toEqual({ content: "Kick things off" }),
    )
    expect(useFirstChatHandoff.getState().handoff).toBeNull()
  })

  it("sends a requested chat message into the open session, without opening a tab", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    act(() => requestChatMessage(ALPHA, 'Adjust the figure "Energy balance": only winter'))

    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/messages")?.body,
      ).toEqual({ content: 'Adjust the figure "Energy balance": only winter' }),
    )
    expect(useChatMessageIntent.getState().intent).toBeNull()
    expect(http.requests.some((r) => r.method === "POST" && r.path === SESSIONS_PATH)).toBe(false)
    expect(useTabStore.getState().projects[ALPHA]?.groups[0].entries ?? []).toEqual([])
  })

  it("makes a session for a requested chat message when the project has none", async () => {
    routes({ sessions: [] })
    // A client under the test's control: createAgentSession refetches the list
    // through the app's module-level singleton, stood in for below.
    const client = testQueryClient()
    const Wrapper = wrapper(client, ["/"])
    render(
      <Wrapper>
        <AuthProvider>
          <ProjectAssistantPanel projectId={ALPHA} />
        </AuthProvider>
      </Wrapper>,
    )
    await screen.findByPlaceholderText(/ask/i)

    http.reply(session("s1", "New session", ALPHA))
    act(() => requestChatMessage(ALPHA, "Adjust the figure"))

    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "POST" && r.path === SESSIONS_PATH)?.body).toEqual({
        project_id: ALPHA,
      }),
    )
    // Once the created session lists, it opens and takes the message.
    http.route(SESSIONS_PATH, [session("s1", "New session", ALPHA)])
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["agent-sessions"] })
    })
    await waitFor(() => expect(openSessionName()).toBe("New session"))
    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/messages")?.body,
      ).toEqual({ content: "Adjust the figure" }),
    )
  })

  it("ignores a chat message request meant for a different project", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    act(() => requestChatMessage(BETA, "Adjust the figure"))
    await new Promise((resolve) => setTimeout(resolve, 20))

    expect(http.requests.some((r) => r.method === "POST" && r.path.endsWith("/messages"))).toBe(false)
    expect(useChatMessageIntent.getState().intent).toEqual({ projectId: BETA, message: "Adjust the figure" })
  })

  it("ignores a first-chat handoff meant for a different project", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    useFirstChatHandoff.setState({
      handoff: { projectId: BETA, sessionId: "s9", message: { content: "Kick things off" } },
    })

    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(useFirstChatHandoff.getState().handoff).toEqual({
      projectId: BETA,
      sessionId: "s9",
      message: { content: "Kick things off" },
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
      permissions: ["system:manage"],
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
    routes({ agent: "unconfigured", mode: "server", permissions: ["system:manage"] })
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

describe("ChatHistoryPopover", () => {
  const NOW = Date.now()
  const DAY = 24 * 60 * 60 * 1000
  const agoIso = (ms: number) => new Date(NOW - ms).toISOString()

  const sessionAt = (id: string, name: string, updatedAt: string) => ({
    ...session(id, name, ALPHA),
    updated_at: updatedAt,
  })

  const GROUPED = [
    sessionAt("s1", "Grid capacity", agoIso(0)),
    sessionAt("s2", "Cost curve", agoIso(DAY)),
    sessionAt("s3", "Old scenario", agoIso(400 * DAY)),
  ]

  it("shows the active session's title on the trigger, closed", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    expect(historyTrigger()).toHaveAttribute("aria-expanded", "false")
  })

  it("opens a listbox grouped by day, with the active option selected", async () => {
    routes({ sessions: GROUPED })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    const listbox = await screen.findByRole("listbox", { name: "Chats" })
    expect(within(listbox).getByRole("group", { name: "Today" })).toBeInTheDocument()
    expect(within(listbox).getByRole("group", { name: "Yesterday" })).toBeInTheDocument()
    expect(within(listbox).getAllByRole("group")).toHaveLength(3)
    expect(within(listbox).getByRole("option", { name: /Grid capacity/ })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(within(listbox).getByRole("option", { name: /Cost curve/ })).toHaveAttribute(
      "aria-selected",
      "false",
    )
  })

  it("narrows options by search, and shows No chats match for no hits", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    const search = await screen.findByRole("textbox", { name: "Search chats" })
    await userEvent.type(search, "cost")

    expect(screen.getByRole("option", { name: /Cost curve/ })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /Grid capacity/ })).not.toBeInTheDocument()

    await userEvent.clear(search)
    await userEvent.type(search, "nothing matches this")
    expect(screen.getByText("No chats match")).toBeInTheDocument()
  })

  it("selects the next session with ArrowDown then Enter", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    await screen.findByRole("textbox", { name: "Search chats" })
    await userEvent.keyboard("{ArrowDown}")
    await userEvent.keyboard("{Enter}")

    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("switches the title and closes the popover when an option is clicked", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    await userEvent.click(await screen.findByRole("option", { name: /Cost curve/ }))

    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
    expect(screen.queryByRole("listbox", { name: "Chats" })).not.toBeInTheDocument()
  })

  it("shows the unfiltered total in the footer, unchanged by the search filter", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    expect(await screen.findByText("All chats (2)")).toBeInTheDocument()

    await userEvent.type(await screen.findByRole("textbox", { name: "Search chats" }), "cost")
    expect(screen.getByText("All chats (2)")).toBeInTheDocument()
  })

  it("reads No chats on the trigger and No chats yet in the popover when the project has none", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("No chats"))

    await openHistory()
    expect(await screen.findByText("No chats yet")).toBeInTheDocument()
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
    useTabStore.getState().open({ kind: "network", path: "n1" })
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

  /** mod+alt+B, the desktop way to hide and show the chat without the header. */
  const pressChatKey = () =>
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true, altKey: true }))
    })

  it("shows no header row on a desktop workspace route; mod+alt+B still closes the panel", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderShell(`/projects/${ALPHA}`)

    // Scoped to the main landmark, since other regions may share the "New chat" name.
    const main = (await screen.findAllByRole("main"))[0]
    await within(main).findByRole("button", { name: "New chat" })
    expect(toggles()).toHaveLength(0)
    expect(screen.queryByRole("navigation", { name: /breadcrumb/i })).not.toBeInTheDocument()

    pressChatKey()
    expect(within(main).queryByRole("button", { name: "New chat" })).not.toBeInTheDocument()
  })

  it("keeps the header row with its toggle below md", async () => {
    mobileFlag.set(true)
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderShell(`/projects/${ALPHA}`)

    await screen.findByText("editor area")
    expect(await screen.findByRole("button", { name: /show chat/i })).toBeInTheDocument()
    expect(toggles()).toHaveLength(1)
    expect(screen.getByRole("navigation", { name: /breadcrumb/i })).toBeInTheDocument()
  })

  it("survives the closed panel and reopens it", async () => {
    useWorkspaceLayout.setState({ chat: false })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderShell(`/projects/${ALPHA}`)

    await screen.findByText("editor area")
    const main = (await screen.findAllByRole("main"))[0]
    expect(within(main).queryByRole("button", { name: "New chat" })).not.toBeInTheDocument()

    pressChatKey()
    expect(await within(main).findByRole("button", { name: "New chat" })).toBeInTheDocument()
  })

  it("closes the live stream while hidden and reattaches to the same message on reveal", async () => {
    vi.stubGlobal("EventSource", ScriptedEventSource)
    ScriptedEventSource.instances = []
    ScriptedEventSource.script = [{ event: "text-delta", delta: "Replayed answer." }]
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route("/api/v1/agent/sessions/s1", {
      ...session("s1", "Grid capacity", ALPHA),
      monitors: [],
      live_message_id: "m-live",
    })
    http.route("/api/v1/agent/sessions/s1/messages", [
      {
        id: "m-live",
        role: "assistant",
        parts: { version: 1, parts: [] },
        status: "streaming",
        created_at: "2025-01-01T00:00:00Z",
      },
    ])
    renderShell(`/projects/${ALPHA}`)

    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
    expect(await screen.findByText("Replayed answer.")).toBeInTheDocument()
    const first = ScriptedEventSource.instances[0]
    expect(first.url).toContain("message=m-live")

    pressChatKey()
    await waitFor(() => expect(first.closed).toBe(true))

    pressChatKey()
    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(2))
    expect(ScriptedEventSource.instances[1].url).toContain("message=m-live")
    expect(ScriptedEventSource.instances[1].closed).toBe(false)
    expect(await screen.findByText("Replayed answer.")).toBeVisible()
  })

  it("keeps the header row, without a chat toggle, on non-workspace routes", async () => {
    routes()
    renderShell("/networks")

    await screen.findByText("networks page")
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/version/")).toBe(true))
    expect(toggles()).toHaveLength(0)
    expect(screen.getByRole("navigation", { name: /breadcrumb/i })).toBeInTheDocument()
  })

  it("fills the frame with the placeholder when unconfigured", async () => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    routes({ agent: "unconfigured" })
    renderShell(`/projects/${ALPHA}`)

    expect(await screen.findByText("Assistant not configured")).toBeInTheDocument()
    expect(toggles()).toHaveLength(0)
  })

  it("keeps the chat visible once the preset tab closes, and mod+alt+B cannot hide it", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderShell(`/projects/${ALPHA}`)

    const main = (await screen.findAllByRole("main"))[0]
    await within(main).findByRole("button", { name: "New chat" })
    act(() => useTabStore.getState().close("g1", "network:n1"))

    pressChatKey()
    expect(within(main).getByRole("button", { name: "New chat" })).toBeInTheDocument()
  })
})
