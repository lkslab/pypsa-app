/**
 * The chat toggle trails the editor tab strip on a desktop workspace, so it survives the panel unmounting.
 */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { ProjectAssistantPanel, useActiveSessions } from "@/features/assistant"
import { DEFAULT_FRAME, EditorArea, UrlSync, WorkspaceFrame, useTabStore } from "@/workspace"
import {
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  LIST_META,
  NETWORK_ENTRY,
  VERSION,
  renderApp,
  stubFetch,
  type FetchStub,
  emptyMapBoard,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { components } from "@/lib/api/schema"
import { AppShell } from "./AppShell"

const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const BETA = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

const SESSIONS_PATH = "/api/v1/agent/sessions/"

const project = (id: string, name: string) => ({
  id,
  name,
  description: null,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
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
  useActiveSessions.setState({ activeSessions: {} })
  useTabStore.setState({ projects: {}, activeProjectId: null, frame: { ...DEFAULT_FRAME } })
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

interface SetupOptions {
  agent?: "unconfigured" | "ready"
  sessions?: ReturnType<typeof session>[]
}

const routes = ({ agent = "ready", sessions = [] }: SetupOptions = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode: "server", agent })
  http.route("/api/v1/auth/me", {
    id: "u1",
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
  http.route(`/api/v1/projects/${ALPHA}/boards/map`, emptyMapBoard(ALPHA))
  // The network tab the tests open mounts the real network pane.
  const nets = `/api/v1/projects/${ALPHA}/networks`
  http.route(`${nets}/detail`, { ...NETWORK_ENTRY, effective_role: "owner" })
  http.route(`${nets}/map`, EMPTY_MAP_GEO)
  http.route(`${nets}/map/sources`, EMPTY_MAP_SOURCES)
  // A network tab opens on Results: an empty board for it to read.
  http.route(`/api/v1/projects/${ALPHA}/boards/network`, {
    scope_kind: "network",
    scope_id: NETWORK_ENTRY.path,
    name: NETWORK_ENTRY.name,
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  http.route(`${nets}/components/Carrier`, {
    columns: [],
    attributes: {},
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 50,
    offset: 0,
    total: 0,
  })
  http.route(SESSIONS_PATH, sessions)
  // Every session the panel may open answers its view, since an unrouted view has no `seq`.
  for (const s of sessions) http.route(viewPath(s.id), view(s), 200)
}

const renderShell = (path: string) =>
  renderApp(
    <Routes>
      <Route element={<AppShell />}>
        <Route
          path="projects/:projectId/*"
          element={
            <>
              <UrlSync />
              <WorkspaceFrame chat={() => <ProjectAssistantPanel projectId={ALPHA} />}>
                <EditorArea />
              </WorkspaceFrame>
            </>
          }
        />
        <Route path="networks" element={<div>networks page</div>} />
      </Route>
    </Routes>,
    { route: path, stub: http },
  )

/** Every chat toggle on screen, open or closed state. */
const toggles = () => screen.queryAllByRole("button", { name: /(hide|show) chat/i })

describe("tab strip chat toggle", () => {
  beforeEach(() => {
    // A tab open so the toggle stays clickable rather than the chat filling the frame.
    useTabStore.getState().setActiveProject(ALPHA)
    useTabStore.getState().open({ kind: "network", path: "n1", projectId: ALPHA })
  })

  it("shows one toggle, inside the tab strip, and it closes the panel", async () => {
    routes({ sessions: [session("s1", "Grid capacity")] })
    renderShell(`/projects/${ALPHA}`)

    // Other regions share the Start chat name, so scope to main.
    const main = (await screen.findAllByRole("main"))[0]
    await within(main).findByRole("button", { name: "Start chat" })
    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggles()).toHaveLength(1)
    expect(toggle.closest("[data-tabstrip]")).not.toBeNull()
    expect(toggle).toHaveAttribute("aria-pressed", "true")

    await userEvent.click(toggle)
    expect(within(main).queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
  })

  it("survives the closed panel and reopens it", async () => {
    useTabStore.setState({ frame: { ...DEFAULT_FRAME, chat: false } })
    routes({ sessions: [session("s1", "Grid capacity")] })
    renderShell(`/projects/${ALPHA}`)

    await screen.findAllByRole("tablist")
    const main = (await screen.findAllByRole("main"))[0]
    const toggle = await screen.findByRole("button", { name: /show chat/i })
    expect(toggle).toHaveAttribute("aria-pressed", "false")
    expect(within(main).queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()

    await userEvent.click(toggle)
    expect(await within(main).findByRole("button", { name: "Start chat" })).toBeInTheDocument()
  })

  it("closes the session stream while hidden and reopens it on reveal, the reply still on screen", async () => {
    ScriptedEventSource.script = [
      { event: "text-delta", message_id: "m-live", delta: "Replayed answer." },
    ]
    routes({ sessions: [session("s1", "Grid capacity")] })
    http.route(
      viewPath("s1"),
      view(session("s1", "Grid capacity"), {
        messages: [
          {
            id: "m-live",
            role: "assistant",
            parts: { version: 1, parts: [] },
            parts_seq: "0",
            active: true,
            status: "streaming",
            created_at: "2025-01-01T00:00:00Z",
          },
        ],
      }),
      200,
    )
    renderShell(`/projects/${ALPHA}`)

    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
    expect(await screen.findByText(/Replayed answer\./)).toBeInTheDocument()
    const first = ScriptedEventSource.instances[0]
    expect(first.url).toContain("/api/v1/agent/sessions/s1/stream")

    await userEvent.click(await screen.findByRole("button", { name: /hide chat/i }))
    await waitFor(() => expect(first.closed).toBe(true))

    await userEvent.click(await screen.findByRole("button", { name: /show chat/i }))
    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(2))
    expect(ScriptedEventSource.instances[1].url).toContain("/api/v1/agent/sessions/s1/stream")
    expect(ScriptedEventSource.instances[1].closed).toBe(false)
    // The reopen replays the delta under a fresh log id; the text stays on screen either way.
    expect(await screen.findByText(/Replayed answer\./)).toBeVisible()
  })

  it("stays off non-workspace routes", async () => {
    // No UrlSync mounts on /networks, so no project is active there.
    useTabStore.getState().setActiveProject(null)
    routes()
    renderShell("/networks")

    await screen.findByText("networks page")
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/version/")).toBe(true))
    expect(toggles()).toHaveLength(0)
  })

  it("fills the frame with the placeholder and has no toggle when unconfigured", async () => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    routes({ agent: "unconfigured" })
    renderShell(`/projects/${ALPHA}`)

    expect(await screen.findByText("Assistant not configured")).toBeInTheDocument()
    // The chat fills the frame, there is no strip and the chat cannot be hidden.
    expect(toggles()).toHaveLength(0)
  })

  it("drops the toggle with the strip once the preset tab closes, keeping the chat visible", async () => {
    routes({ sessions: [session("s1", "Grid capacity")] })
    renderShell(`/projects/${ALPHA}`)

    const main = (await screen.findAllByRole("main"))[0]
    await within(main).findByRole("button", { name: "Start chat" })
    act(() => useTabStore.getState().close("g1", "network:n1"))

    await waitFor(() => expect(toggles()).toHaveLength(0))
    expect(within(main).getByRole("button", { name: "Start chat" })).toBeInTheDocument()
  })
})
