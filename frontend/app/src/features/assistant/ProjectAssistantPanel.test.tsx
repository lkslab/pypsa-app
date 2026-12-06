/**
 * The assistant inside a project workspace. What is pinned here is the scoping
 * and the memory. The panel only ever asks for its own project's sessions, a
 * session it starts is filed under that project, and each project remembers the
 * session it was last on.
 */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { QueryBoundary } from "@/components/QueryBoundary"
import { AppDialogs } from "@/shell"
import { useDialogStore } from "@/stores/dialogs"
import { DEFAULT_FRAME, groupsOf, show, tabKey, useTabStore, useUnseen } from "@/workspace"
import { resetAttention } from "@/workspace/attention"
import { requestChatMessage, requestNewChat, useActiveSessions } from "./sessions"
import {
  LIST_META,
  RUN,
  VERSION,
  apiRequests,
  renderApp,
  stubFetch,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { components } from "@/lib/api/schema"
import type { WireFrame } from "@/lib/api/types"
import ProjectAssistantPanel from "./ProjectAssistantPanel"
import { holdBack } from "./chat-pane.test.fixtures"
import { clearChatDraft, newChatDraftKey, peekChatDraft, sessionDraftKey } from "./drafts"

const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const BETA = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
const ME = "u1"

const SESSIONS_PATH = "/api/v1/agent/sessions/"
const S1_MESSAGES = "/api/v1/agent/sessions/s1/messages"
const S9_MESSAGES = "/api/v1/agent/sessions/s9/messages"

const project = (
  id: string,
  name: string,
  effective_role: "owner" | "editor" | "viewer" = "owner",
) => ({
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
const view = (
  s: ReturnType<typeof session>,
  over: Partial<AgentSessionView> = {},
): AgentSessionView => ({
  ...s,
  seq: "0",
  monitors: [],
  messages: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  ...over,
})

const viewPath = (id: string) => `/api/v1/agent/sessions/${id}`

let http: FetchStub

beforeEach(() => {
  vi.clearAllMocks()
  useActiveSessions.setState({ activeSessions: {}, pendingMessage: {} })
  useTabStore.setState({ projects: {}, activeProjectId: null, frame: { ...DEFAULT_FRAME } })
  useDialogStore.setState({ open: null })
  resetAttention()
  http = stubFetch()
  http.route("/api/v1/agent/topics", [])
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
  // The draft stash outlives the panel, so tests sharing a session must not inherit text.
  for (const key of [sessionDraftKey("s1"), sessionDraftKey("s9"), newChatDraftKey(ALPHA)])
    clearChatDraft(key)
})

interface SetupOptions {
  agent?: "unconfigured" | "ready"
  modelManagement?: "admin_page" | "settings_dialog" | null
  pixiAvailable?: boolean
  sessions?: ReturnType<typeof session>[]
}

const routes = ({
  agent = "ready",
  modelManagement = null,
  pixiAvailable = true,
  sessions = [],
}: SetupOptions = {}) => {
  http.route("/api/v1/version/", {
    ...VERSION,
    agent,
    model_management: modelManagement,
    pixi_available: pixiAvailable,
  })
  http.route("/api/v1/auth/me", {
    id: ME,
    username: "alice",
    role: "member",
    status: "active",
    created_at: "2025-01-01T00:00:00Z",
  })
  http.route("/api/v1/projects/", {
    data: [project(ALPHA, "Alpha"), project(BETA, "Beta")],
    meta: { ...LIST_META, total: 2, count: 2 },
  })
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha"))
  http.route(`/api/v1/projects/${ALPHA}/contents`, {
    reports: [],
    runs: [],
    sessions: [],
    other_session_count: 0,
  })
  http.route(`/api/v1/projects/${ALPHA}/networks`, { data: [] })
  http.route(`/api/v1/projects/${BETA}`, project(BETA, "Beta"))
  http.route(`/api/v1/projects/${BETA}/contents`, {
    reports: [],
    runs: [],
    sessions: [],
    other_session_count: 0,
  })
  http.route(`/api/v1/projects/${BETA}/networks`, { data: [] })
  http.route("/api/v1/runs/run-1", { ...RUN, id: "run-1", status: "RUNNING" })
  http.route(S9_MESSAGES, { message_id: "m9" })
  http.route(SESSIONS_PATH, sessions)
  // Every session the panel may open answers its view; the listed ones override the defaults.
  for (const s of [
    session("s1", "Grid capacity"),
    session("s2", "Cost curve"),
    session("s9", "New session"),
    ...sessions,
  ]) {
    http.route(viewPath(s.id), view(s), 200)
  }
}

const renderUi = (ui: React.ReactNode, path = "/") =>
  renderApp(
    <>
      {ui}
      <AppDialogs />
    </>,
    { route: path, stub: http },
  )

/** The filter the last session list request carried, parsed. */
const lastSessionFilter = () => {
  const url = http.requests
    .filter((r) => r.method === "GET" && r.path === SESSIONS_PATH)
    .at(-1)!.url
  const raw = new URL(url).searchParams.get("filter_q")
  return raw ? JSON.parse(raw) : null
}

const projectFacet = (value: string) => ({ type: "in", field: "project", values: [value] })

const TWO = [session("s1", "Grid capacity", ALPHA), session("s2", "Cost curve", ALPHA)]

const postsTo = (path: string) =>
  http.requests.filter((r) => r.method === "POST" && r.path === path)
const s1Posts = () => postsTo(S1_MESSAGES)
const errorToasts = () => toasts().filter((t) => t.kind === "error")

/** The session the panel header names as open. */
const openSessionName = () => screen.getByTestId("active-session-name").textContent

/** The history popover's trigger button, carrying the title text and aria-expanded. */
const historyTrigger = () =>
  screen.getByTestId("active-session-name").closest("button") as HTMLButtonElement

/** Open the chat-history popover from the header trigger. */
const openHistory = async () => userEvent.click(historyTrigger())

/** Open the header's Chat menu (Rename/Delete for the active session). */
const openChatMenu = async () =>
  userEvent.click(await screen.findByRole("button", { name: "Chat menu" }))

/** Open a history row's own overflow menu (Rename/Delete for that row). */
const openRowMenu = async (name: string) =>
  userEvent.click(await screen.findByRole("button", { name: `Actions for ${name}` }))

describe("ProjectAssistantPanel", () => {
  it("throws a failing session view to the boundary with the server's detail, and retry refetches it", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), { detail: "Session store is down" }, 500)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    expect(await screen.findByText("Session store is down")).toBeInTheDocument()

    http.route(viewPath("s1"), view(session("s1", "Grid capacity", ALPHA)), 200)
    await userEvent.click(screen.getByRole("button", { name: /^retry$/i }))
    expect(await screen.findByText("Grid capacity")).toBeInTheDocument()
  })

  it("answers a session 404 inside the panel and leaves the workspace boundary alone", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), { detail: "Not found" }, 404)
    const onNotFound = vi.fn()
    renderApp(
      <QueryBoundary onNotFound={onNotFound}>
        <ProjectAssistantPanel projectId={ALPHA} />
      </QueryBoundary>,
      { stub: http },
    )
    expect(await screen.findByText("This chat is no longer available")).toBeInTheDocument()
    expect(onNotFound).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole("button", { name: "Start chat" }))
    await waitFor(() => expect(openSessionName()).toBe("Untitled chat"))
    expect(screen.queryByText("This chat is no longer available")).not.toBeInTheDocument()
  })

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
    expect(screen.getByRole("button", { name: "Start chat" })).toBeInTheDocument()
    await waitFor(() => expect(openSessionName()).toBe("No chats"))
  })

  it("creates the session on the first message send, then opens it", async () => {
    routes({ sessions: [] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    const box = await screen.findByPlaceholderText(/ask/i)
    http.reply(session("s9", "New session", ALPHA))
    // The refetch after the create carries the new session.
    http.route(SESSIONS_PATH, [session("s9", "New session", ALPHA)])
    await userEvent.type(box, "Hello there")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "POST" && r.path === SESSIONS_PATH)?.body,
      ).toEqual({ project_id: ALPHA }),
    )
    // The create landed, so the created session opens in the cache the composer wrote.
    await waitFor(() => expect(openSessionName()).toBe("New session"))
  })

  it("creates the session on the first message, posts it there and shows it", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await userEvent.click(screen.getByRole("button", { name: "Start chat" }))
    const box = await screen.findByPlaceholderText(/ask/i)
    http.reply(session("s9", "New session", ALPHA))
    // The refetch after the create carries the new session.
    http.route(SESSIONS_PATH, [session("s9", "New session", ALPHA), ...TWO])
    await userEvent.type(box, "Into the new one")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(openSessionName()).toBe("New session"))
    await waitFor(() =>
      expect(
        http.requests.find(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
        )?.body,
      ).toEqual({ content: "Into the new one", context: { focused: null, open: [] } }),
    )
    expect(
      http.requests.some(
        (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/messages",
      ),
    ).toBe(false)
  })

  it("swaps to the new-chat composer when Start chat is clicked with a session open", async () => {
    routes({ sessions: TWO })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await userEvent.click(screen.getByRole("button", { name: "Start chat" }))

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(openSessionName()).toBe("Untitled chat")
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

  it("shows a skeleton, not the composer, while a remembered session's list loads", async () => {
    useActiveSessions.setState({ activeSessions: { [ALPHA]: "s2" } })
    routes({ sessions: TWO })
    holdBack(SESSIONS_PATH, 300)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByTestId("panel-loading")).toBeInTheDocument()
    expect(
      screen.queryByRole("heading", { name: "Where would you like to start?" }),
    ).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/ask/i)).not.toBeInTheDocument()

    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
    expect(await screen.findByPlaceholderText(/ask/i)).toBeInTheDocument()
    expect(screen.queryByTestId("panel-loading")).not.toBeInTheDocument()
  })

  it("falls back to the first session when the remembered one is gone", async () => {
    useActiveSessions.setState({ activeSessions: { [ALPHA]: "deleted-elsewhere" } })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("deleted-elsewhere"), { detail: "Not found" }, 404)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(apiRequests(http).some((r) => r.path === viewPath("deleted-elsewhere"))).toBe(false)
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
    // which invalidates only the detail key (agentKeys.session), never the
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

  it("hides Start chat, Chat menu and row actions for a viewer, who can still open and pick from history", async () => {
    routes({ sessions: TWO })
    http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha", "viewer"))
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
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
    expect(openSessionName()).toBe("Untitled chat")
  })

  it("sends a requested chat message through the active session and clears it", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route("/api/v1/agent/sessions/s1/messages", { message_id: "m1" })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() =>
      expect(
        http.requests.filter(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/messages",
        ),
      ).toHaveLength(1),
    )
    const sent = http.requests.find((r) => r.path === "/api/v1/agent/sessions/s1/messages")!
    expect(sent.body).toMatchObject({ content: "Adjust this chart" })
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBeUndefined()
  })

  it("keeps a requested message when sending it to the active session fails", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(S1_MESSAGES, { detail: "boom" }, 500)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() =>
      expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("Adjust this chart"),
    )
    expect(peekChatDraft(sessionDraftKey("s1"))).toBe("Adjust this chart")
    expect(errorToasts()).toEqual([{ kind: "error", message: "boom" }])
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBeUndefined()
  })

  it("puts a rejected requested message in front of the text already typed", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(S1_MESSAGES, { detail: "boom" }, 500)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "My own words")

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    const joined = "Adjust this chart\n\nMy own words"
    await waitFor(() => expect(screen.getByPlaceholderText(/ask/i)).toHaveValue(joined))
    expect(peekChatDraft(sessionDraftKey("s1"))).toBe(joined)
  })

  it("holds a requested message while a send is in flight, then sends it once", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(S1_MESSAGES, { message_id: "m1" })
    holdBack(S1_MESSAGES, 200, "POST")
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "Typed first")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    expect(screen.getByPlaceholderText(/ask/i)).toBeDisabled()

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBe("Adjust this chart")

    await waitFor(() => expect(s1Posts()).toHaveLength(2))
    expect(s1Posts().map((r) => (r.body as { content: string }).content)).toEqual([
      "Typed first",
      "Adjust this chart",
    ])
    await new Promise((resolve) => setTimeout(resolve, 300))
    expect(s1Posts()).toHaveLength(2)
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBeUndefined()
  })

  it("creates a session, then sends, when the project has no chat", async () => {
    routes({ sessions: [] })
    http.route(
      SESSIONS_PATH,
      (r: { method: string }) => (r.method === "POST" ? session("s9", "New session") : []),
      200,
    )
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await screen.findByRole("heading", { name: "Where would you like to start?" })

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() =>
      expect(
        http.requests.some(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
        ),
      ).toBe(true),
    )
    expect(useActiveSessions.getState().activeSessions[ALPHA]).toBe("s9")
  })

  it("keeps a requested message when sending it to a freshly created session fails", async () => {
    routes({ sessions: [] })
    http.route(
      SESSIONS_PATH,
      (r: { method: string }) => (r.method === "POST" ? session("s9", "New session") : []),
      200,
    )
    http.route(S9_MESSAGES, { detail: "boom" }, 500)
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await screen.findByRole("heading", { name: "Where would you like to start?" })
    // The refetch after the create carries the new session.
    http.route(
      SESSIONS_PATH,
      (r: { method: string }) =>
        r.method === "POST" ? session("s9", "New session") : [session("s9", "New session")],
      200,
    )

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() => expect(useActiveSessions.getState().activeSessions[ALPHA]).toBe("s9"))
    expect(peekChatDraft(sessionDraftKey("s9"))).toBe("Adjust this chart")
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Adjust this chart")
    expect(errorToasts()).toEqual([{ kind: "error", message: "boom" }])
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBeUndefined()
  })

  it("holds a requested message while the session list loads, then sends it once", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(S1_MESSAGES, { message_id: "m1" })
    holdBack(SESSIONS_PATH, 300)
    act(() => requestChatMessage(ALPHA, "Adjust this chart"))
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByTestId("panel-loading")).toBeInTheDocument()
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBe("Adjust this chart")

    await waitFor(() => expect(s1Posts()).toHaveLength(1))
    expect(s1Posts()[0]!.body).toMatchObject({ content: "Adjust this chart" })
    await new Promise((resolve) => setTimeout(resolve, 200))
    expect(s1Posts()).toHaveLength(1)
    expect(postsTo(SESSIONS_PATH)).toHaveLength(0)
  })

  it("leaves the typed new-chat draft alone and sends a requested message with defaults", async () => {
    routes({ sessions: [] })
    http.route(
      SESSIONS_PATH,
      (r: { method: string }) => (r.method === "POST" ? session("s9", "New session") : []),
      200,
    )
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "Half a thought")

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() => expect(postsTo(S9_MESSAGES)).toHaveLength(1))
    expect(postsTo(SESSIONS_PATH).map((r) => r.body)).toEqual([{ project_id: ALPHA }])
    expect(peekChatDraft(newChatDraftKey(ALPHA))).toBe("Half a thought")
  })

  describe("a chart-ref frame", () => {
    const NET = { kind: "network", projectId: ALPHA, path: "n1" } as const
    const REPORT = { kind: "report", projectId: ALPHA, reportId: "r1" } as const
    const chartRef = (): WireFrame => ({
      event: "part",
      message_id: "m1",
      index: 0,
      part: {
        type: "chart-ref",
        entry_id: "e1",
        project_id: ALPHA,
        scope_id: "n1",
        scope_kind: "network",
        title: "Chart",
      },
    })
    const Flags = () => <p data-testid="flags">{useUnseen(tabKey(NET)).join(",")}</p>

    async function openWithActiveReport() {
      routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
      const key = tabKey(REPORT)
      useTabStore.setState({
        activeProjectId: ALPHA,
        projects: {
          [ALPHA]: {
            groups: [
              {
                id: "g1",
                entries: [{ key, desc: REPORT, state: { fields: {}, scratch: {} } }],
                activeKey: key,
              },
            ],
            focusedGroupId: "g1",
          },
        },
      })
      renderUi(
        <>
          <ProjectAssistantPanel projectId={ALPHA} />
          <Flags />
        </>,
      )
      await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))
      await waitFor(() => expect(ScriptedEventSource.instances.length).toBeGreaterThan(0))
      await waitFor(() =>
        expect(http.requests.filter((r) => r.path === viewPath("s1")).length).toBeGreaterThan(1),
      )
      return key
    }
    const group = () => groupsOf(useTabStore.getState())[0]!

    it("opens the network behind the active tab and flags its Results section", async () => {
      const key = await openWithActiveReport()
      act(() => ScriptedEventSource.instances.at(-1)!.emit(chartRef(), "6-0"))
      await waitFor(() => expect(screen.getByTestId("flags")).toHaveTextContent("results"))
      expect(group().entries.map((e) => e.key)).toEqual([key, tabKey(NET)])
      expect(group().activeKey).toBe(key)
    })

    it("does not flag a network already on screen on Results", async () => {
      await openWithActiveReport()
      const hide = show(tabKey(NET), "results")
      act(() => ScriptedEventSource.instances.at(-1)!.emit(chartRef(), "6-0"))
      await waitFor(() => expect(group().entries).toHaveLength(2))
      expect(screen.getByTestId("flags")).toBeEmptyDOMElement()
      hide()
    })
  })

  it("shows a hidden chat when a message is requested", () => {
    useTabStore.setState({ frame: { ...DEFAULT_FRAME, chat: false } })
    act(() => requestChatMessage(ALPHA, "hi"))
    expect(useTabStore.getState().frame.chat).toBe(true)
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBe("hi")
  })

  it("leaves this project alone when a new-chat request targets another", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    act(() => requestNewChat(BETA))

    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(openSessionName()).toBe("Grid capacity")
  })

  it("keeps the composer across a remount when the persisted choice is null", async () => {
    routes({ sessions: TWO })
    useActiveSessions.setState({ activeSessions: { [ALPHA]: null } })
    const { unmount } = renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    await waitFor(() => expect(openSessionName()).toBe("Untitled chat"))
    unmount()
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)
    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
  })

  it("carries no chat toggle of its own, the shell header owns it", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    await screen.findByRole("button", { name: "Start chat" })
    expect(screen.queryByRole("button", { name: /hide chat/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
  })

  it("renders the unconfigured gate through Empty for a local-mode user with no sessions, opening Settings", async () => {
    routes({ agent: "unconfigured", modelManagement: "settings_dialog" })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("No model connected")).toBeInTheDocument()
    expect(screen.queryByText("Assistant not configured")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Connect a model" }))
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: "assistant-model" })
  })

  it("opens no dialog on its own for an unconfigured local user", async () => {
    routes({ agent: "unconfigured", modelManagement: "settings_dialog" })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("No model connected")).toBeInTheDocument()
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("shows the composer and no gate when a model is connected", async () => {
    routes({ modelManagement: "settings_dialog" })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(screen.queryByText("No model connected")).not.toBeInTheDocument()
    expect(screen.queryByText("pixi not found")).not.toBeInTheDocument()
  })

  it("blocks the composer with a pixi notice when pixi is missing", async () => {
    routes({ pixiAvailable: false })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("pixi not found")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Install pixi" })).toHaveAttribute(
      "href",
      "https://pixi.sh/latest/installation/",
    )
    expect(screen.queryByText("Assistant not configured")).not.toBeInTheDocument()
    expect(
      screen.queryByRole("heading", { name: "Where would you like to start?" }),
    ).not.toBeInTheDocument()
  })

  it("shows the pixi notice below the connect button when both are missing", async () => {
    routes({ agent: "unconfigured", modelManagement: "settings_dialog", pixiAvailable: false })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("pixi not found")).toBeInTheDocument()
    expect(screen.getByText("No model connected")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Connect a model" })).toBeInTheDocument()
  })

  it("keeps an existing session readable with a disabled composer when unconfigured", async () => {
    routes({
      agent: "unconfigured",
      modelManagement: "admin_page",
      sessions: [session("s1", "Grid capacity", ALPHA)],
    })
    renderUi(<ProjectAssistantPanel projectId={ALPHA} />)

    expect(await screen.findByText("Grid capacity")).toBeInTheDocument()
    expect(screen.queryByText("Configure a model")).not.toBeInTheDocument()
    const composer = await screen.findByPlaceholderText("No working model yet")
    expect(composer).toBeDisabled()
    expect(screen.getByRole("link", { name: "Manage models" })).toHaveAttribute(
      "href",
      "/admin/models",
    )
  })

  it("shows the same gate, linked to Admin > Models, for a server admin", async () => {
    routes({ agent: "unconfigured", modelManagement: "admin_page" })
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
    routes({ agent: "unconfigured" })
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
