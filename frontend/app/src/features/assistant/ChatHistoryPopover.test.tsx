/**
 * The chat-history popover, mounted through the panel that owns its trigger and session choice.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { DEFAULT_FRAME, useTabStore } from "@/workspace"
import { useActiveSessions } from "./sessions"
import { LIST_META, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { components } from "@/lib/api/schema"
import ProjectAssistantPanel from "./ProjectAssistantPanel"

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
const view = (s: ReturnType<typeof session>): AgentSessionView => ({
  ...s,
  seq: "0",
  monitors: [],
  messages: [],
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

const routes = (sessions: ReturnType<typeof session>[]) => {
  http.route("/api/v1/version/", { ...VERSION, mode: "server", agent: "ready" })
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
  http.route(`/api/v1/projects/${ALPHA}/contents`, { reports: [], runs: [], sessions: [] })
  http.route(`/api/v1/projects/${ALPHA}/networks`, { data: [] })
  http.route(SESSIONS_PATH, sessions)
  // Every session the panel may open answers its view, since an unrouted view has no `seq`.
  for (const s of sessions) http.route(viewPath(s.id), view(s), 200)
}

const renderPanel = () => {
  const Wrapper = wrapper(testQueryClient(), ["/"])
  return render(
    <Wrapper>
      <AuthProvider>
        <ProjectAssistantPanel projectId={ALPHA} />
      </AuthProvider>
    </Wrapper>,
  )
}

const TWO = [session("s1", "Grid capacity"), session("s2", "Cost curve")]

/** The session the panel header names as open. */
const openSessionName = () => screen.getByTestId("active-session-name").textContent

/** The history popover's trigger button, carrying the title text and aria-expanded. */
const historyTrigger = () => screen.getByTestId("active-session-name").closest("button") as HTMLButtonElement

/** Open the chat-history popover from the header trigger. */
const openHistory = async () => userEvent.click(historyTrigger())

describe("ChatHistoryPopover", () => {
  const NOW = Date.now()
  const DAY = 24 * 60 * 60 * 1000
  const agoIso = (ms: number) => new Date(NOW - ms).toISOString()

  const sessionAt = (id: string, name: string, updatedAt: string) => ({
    ...session(id, name),
    updated_at: updatedAt,
  })

  const GROUPED = [
    sessionAt("s1", "Grid capacity", agoIso(0)),
    sessionAt("s2", "Cost curve", agoIso(DAY)),
    sessionAt("s3", "Old scenario", agoIso(400 * DAY)),
  ]

  it("shows the active session's title on the trigger, closed", async () => {
    routes([session("s1", "Grid capacity")])
    renderPanel()
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    expect(historyTrigger()).toHaveAttribute("aria-expanded", "false")
  })

  it("opens a listbox grouped by day, with the active option selected", async () => {
    routes(GROUPED)
    renderPanel()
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
    routes(TWO)
    renderPanel()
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
    routes(TWO)
    renderPanel()
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    await screen.findByRole("textbox", { name: "Search chats" })
    await userEvent.keyboard("{ArrowDown}")
    await userEvent.keyboard("{Enter}")

    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
  })

  it("switches the title and closes the popover when an option is clicked", async () => {
    routes(TWO)
    renderPanel()
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    await userEvent.click(await screen.findByRole("option", { name: /Cost curve/ }))

    await waitFor(() => expect(openSessionName()).toBe("Cost curve"))
    expect(screen.queryByRole("listbox", { name: "Chats" })).not.toBeInTheDocument()
  })

  it("shows the unfiltered total in the footer, unchanged by the search filter", async () => {
    routes(TWO)
    renderPanel()
    await waitFor(() => expect(openSessionName()).toBe("Grid capacity"))

    await openHistory()
    expect(await screen.findByText("All chats (2)")).toBeInTheDocument()

    await userEvent.type(await screen.findByRole("textbox", { name: "Search chats" }), "cost")
    expect(screen.getByText("All chats (2)")).toBeInTheDocument()
  })

  it("reads No chats on the trigger and No chats yet in the popover when the project has none", async () => {
    routes([])
    renderPanel()
    await waitFor(() => expect(openSessionName()).toBe("No chats"))

    await openHistory()
    expect(await screen.findByText("No chats yet")).toBeInTheDocument()
  })
})
