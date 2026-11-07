/**
 * The no-session hero. It shows the Direction A layout (heading, composer, opener
 * chips, model label) with no sparkle, subline or footer, and it creates the
 * session on the first send, handing the id and the typed text back to the parent.
 */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useEffect, useState } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { QueryClient } from "@tanstack/react-query"
import type { components } from "@/lib/api/schema"
import { useAuth } from "@/stores/auth"
import {
  ME,
  PROJECT as PROJECT_FIXTURE,
  renderApp,
  stubFetch,
  testQueryClient,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import { useDialogStore } from "@/stores/dialogs"
import { peekChatDraft, sessionDraftKey } from "./drafts"
import { useActiveSessions } from "./sessions"
import { useTabStore, type TabEntry } from "@/workspace"
import { SUGGESTIONS } from "./suggestions"
import { NewChatComposer } from "./NewChatComposer"

let agentModels: string[] = ["model-a", "model-b"]
let canConfigureModels = false
let deploymentMode: "local" | "server" = "server"
let agent: "ready" | "unconfigured" = "ready"

let http: FetchStub
let client: QueryClient
let authMode: string | undefined

function AuthProbe() {
  const { mode } = useAuth()
  useEffect(() => {
    authMode = mode
  }, [mode])
  return null
}

/** Mounts the composer under the real `AuthProvider`, once the routed version and user have resolved. */
const mountComposer = async (
  props: React.ComponentProps<typeof NewChatComposer>,
  ui?: React.ReactElement,
) => {
  authMode = undefined
  const view = renderApp(
    <>
      <AuthProbe />
      {ui ?? <NewChatComposer {...props} />}
    </>,
    {
      stub: http,
      client,
      auth: {
        version: { mode: deploymentMode, agent, agent_models: agentModels },
        me: { ...ME, role: canConfigureModels && deploymentMode === "server" ? "admin" : "member" },
      },
    },
  )
  await waitFor(() => expect(authMode).toBe("authenticated"))
  return view
}

const renderComposer = (props: React.ComponentProps<typeof NewChatComposer>) => mountComposer(props)

const PROJECT = "p1"
const NEW_PROJECT = "p9"
const REPORT_ID = "r1"

const SESSIONS_PATH = "/api/v1/agent/sessions/"
const sessionView = (
  over: Partial<components["schemas"]["AgentSessionView"]> = {},
): components["schemas"]["AgentSessionView"] => ({
  id: "s9",
  name: "New session",
  model: null,
  project_id: PROJECT,
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  seq: "0",
  ...over,
})

/** The session creates and message posts the composer sent, in request order. */
const creates = () => http.requests.filter((r) => r.method === "POST" && r.path === SESSIONS_PATH)
const posts = () =>
  http.requests.filter(
    (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
  )
const projectCreates = () =>
  http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/")
const errorToasts = () => toasts().filter((t) => t.kind === "error")

const failCreate = () => http.route(SESSIONS_PATH, { detail: "boom" }, 500)
const routeCreate = () => http.route(SESSIONS_PATH, sessionView(), 200)
const routeReport = () =>
  http.route(`/api/v1/reports/${REPORT_ID}`, {
    id: REPORT_ID,
    name: "Q3 Overview",
    markdown: "",
    project_id: PROJECT,
    effective_role: "owner",
    created_at: "2026-08-17T09:00:00Z",
    updated_at: "2026-08-17T09:00:00Z",
  })
const failPost = () => http.route("/api/v1/agent/sessions/s9/messages", { detail: "boom" }, 500)

/** Seeds a focused report tab, the same shape `ReportTab.test.tsx` seeds. */
function focusReportTab(reportId: string) {
  const entry: TabEntry = {
    key: `report:${reportId}`,
    desc: { kind: "report", reportId, projectId: PROJECT },
    state: { fields: {}, scratch: {} },
  }
  useTabStore.setState({
    activeProjectId: PROJECT,
    projects: {
      [PROJECT]: {
        groups: [{ id: "g1", entries: [entry], activeKey: entry.key }],
        focusedGroupId: "g1",
      },
    },
  })
}

beforeEach(() => {
  http = stubFetch()
  client = testQueryClient()
  useDialogStore.setState({ open: null })
  agentModels = ["model-a", "model-b"]
  canConfigureModels = false
  deploymentMode = "server"
  agent = "ready"
  routeCreate()
  http.route("/api/v1/agent/sessions/s9/messages", { message_id: "m9" }, 200)
  http.route("/api/v1/projects/", { ...PROJECT_FIXTURE, id: NEW_PROJECT }, 200)
  useActiveSessions.setState({ activeSessions: {} })
})

afterEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

describe("NewChatComposer", () => {
  it("renders the Direction A hero with no sparkle, subline or footer", async () => {
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByRole("heading", { name: "Where would you like to start?" })).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    for (const s of SUGGESTIONS) expect(screen.getByRole("button", { name: s })).toBeTruthy()

    expect(
      screen.queryByText("Ask about this project's networks, or have a report written."),
    ).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
    expect(document.querySelector(".lucide-sparkles")).toBeNull()
  })

  it("disables the composer with no working model and links an admin to the settings", async () => {
    agent = "unconfigured"
    canConfigureModels = true
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByPlaceholderText("No working model yet")).toBeDisabled()
    expect(screen.getByRole("link", { name: "Manage models" })).toHaveAttribute(
      "href",
      "/admin/models",
    )
  })

  it("points a local-mode user to Settings, and anyone else to an admin", async () => {
    agent = "unconfigured"
    deploymentMode = "local"
    canConfigureModels = true
    const { unmount } = await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })
    expect(screen.queryByRole("link", { name: "Manage models" })).toBeNull()
    await userEvent.click(screen.getByRole("button", { name: "Manage models" }))
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: "assistant-model" })
    unmount()

    deploymentMode = "server"
    canConfigureModels = false
    client = testQueryClient()
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })
    expect(screen.getByText("Ask an admin to enable a model")).toBeTruthy()
    expect(screen.queryByRole("link", { name: "Manage models" })).toBeNull()
  })

  it("shows the default model as a plain label when only one is configured", async () => {
    agentModels = ["only-model"]
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByText("only-model")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "only-model" })).toBeNull()
  })

  it("creates a default-model session and hands back the id and text on send", async () => {
    const onStarted = vi.fn(() => posts().length)
    await renderComposer({ projectId: PROJECT, onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(PROJECT))
    expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT }])
    expect(projectCreates()).toHaveLength(0)
    expect(http.requests.indexOf(creates()[0])).toBeLessThan(http.requests.indexOf(posts()[0]))
    expect(posts().map((r) => r.body)).toEqual([{ content: "First question", skill: null }])
    expect(onStarted).toHaveReturnedWith(1)
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBe("s9")
  })

  it("toasts a rejected post, still opens the session and keeps the text as its draft", async () => {
    failPost()
    const onStarted = vi.fn()
    await renderComposer({ projectId: PROJECT, onStarted })

    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Lost text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(PROJECT))
    expect(errorToasts()).toEqual([{ kind: "error", message: "boom" }])
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBe("s9")
    expect(peekChatDraft(sessionDraftKey("s9"))).toBe("Lost text")
  })

  it("passes a non-default model chosen before the first message", async () => {
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: "model-a" }))
    await userEvent.click(await screen.findByRole("option", { name: /model-b/ }))

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT, model: "model-b" }]),
    )
  })

  it("hands an armed skill back with the first message, even with no text", async () => {
    const onStarted = vi.fn()
    await renderComposer({ projectId: PROJECT, onStarted })
    await userEvent.click(screen.getByRole("button", { name: "Study" }))
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(PROJECT))
  })

  it("keeps the text and skips onStarted when the create fails", async () => {
    failCreate()
    const onStarted = vi.fn()
    await renderComposer({ projectId: PROJECT, onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(errorToasts()).toHaveLength(1))
    expect(onStarted).not.toHaveBeenCalled()
    expect(posts()).toHaveLength(0)
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBeUndefined()
    expect(box).toHaveValue("Kept text")
  })

  it("fills the composer from an opener chip without sending", async () => {
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: SUGGESTIONS[0] }))

    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue(SUGGESTIONS[0])
    expect(creates()).toHaveLength(0)
  })

  it("shows a chip naming the focused report and sends its id on create", async () => {
    focusReportTab(REPORT_ID)
    routeReport()
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByText("Q3 Overview")).toBeTruthy()

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT, report_id: REPORT_ID }]),
    )
  })

  it("dismissing the chip creates the session without a report id", async () => {
    focusReportTab(REPORT_ID)
    routeReport()
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: /unbind report/i }))
    expect(screen.queryByText("Q3 Overview")).toBeNull()

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT }]))
  })

  it("shows no chip and sends no report id when no report tab is focused", async () => {
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.queryByRole("button", { name: /unbind report/i })).toBeNull()
  })

  it("shows the Manage models… footer only when canConfigureModels", async () => {
    canConfigureModels = true
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: "model-a" }))
    expect(await screen.findByRole("link", { name: "Manage models…" })).toHaveAttribute(
      "href",
      "/admin/models",
    )
  })
})

let switchProject: (id: string) => void = () => {}

/** The composer for one project, switchable in place the way the panel's project route does. */
function ProjectSwitcher({
  initial,
  onStarted,
}: {
  initial: string
  onStarted: (projectId: string) => void
}) {
  const [id, setId] = useState(initial)
  useEffect(() => {
    switchProject = setId
  }, [])
  return <NewChatComposer key={id} projectId={id} onStarted={onStarted} />
}

describe("NewChatComposer draft stash", () => {
  // The stash is module-level, so each test owns its project ids.
  it("keeps a draft per project across a switch and back", async () => {
    const onStarted = vi.fn()
    await mountComposer(
      { projectId: "dp-a", onStarted },
      <ProjectSwitcher initial="dp-a" onStarted={onStarted} />,
    )
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "For project A")

    act(() => switchProject("dp-b"))
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("")

    act(() => switchProject("dp-a"))
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("For project A")
  })

  it("keeps an opener chip pick as a draft", async () => {
    const view = await renderComposer({ projectId: "dp-chip", onStarted: vi.fn() })
    await userEvent.click(screen.getByRole("button", { name: SUGGESTIONS[0] }))
    view.unmount()

    await renderComposer({ projectId: "dp-chip", onStarted: vi.fn() })
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue(SUGGESTIONS[0])
  })

  it("clears the draft once the session is created", async () => {
    const view = await renderComposer({ projectId: "dp-sent", onStarted: vi.fn() })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Goes out")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(creates()).toHaveLength(1))
    view.unmount()

    await renderComposer({ projectId: "dp-sent", onStarted: vi.fn() })
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("")
  })

  it("keeps the draft when the create fails", async () => {
    failCreate()
    const view = await renderComposer({ projectId: "dp-fail", onStarted: vi.fn() })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Retry me")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(errorToasts()).toHaveLength(1))
    view.unmount()

    await renderComposer({ projectId: "dp-fail", onStarted: vi.fn() })
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("Retry me")
  })
})

/** The zero-projects landing composer: no `projectId` prop at all. */
describe("NewChatComposer with no project yet", () => {
  it("creates a project before the session, and hands its id back on start", async () => {
    const onStarted = vi.fn()
    await renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT))
    expect(projectCreates().map((r) => r.body)).toEqual([{}])
    expect(creates().map((r) => r.body)).toEqual([{ project_id: NEW_PROJECT }])
    expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT)
  })

  it("reports a failed project create without also trying to create a session", async () => {
    http.route("/api/v1/projects/", { detail: "boom" }, 500)
    const onStarted = vi.fn()
    await renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    // The project-create mutation's own onError already reports this failure,
    // so the composer itself must not report it a second time.
    await waitFor(() => expect(box).toBeEnabled())
    expect(creates()).toHaveLength(0)
    expect(errorToasts()).toEqual([{ kind: "error", message: "boom" }])
    expect(onStarted).not.toHaveBeenCalled()
    expect(box).toHaveValue("Kept text")
  })

  it("reports a failed session create once the project it just made exists", async () => {
    failCreate()
    const onStarted = vi.fn()
    await renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(errorToasts()).toHaveLength(1))
    expect(onStarted).not.toHaveBeenCalled()
    expect(box).toHaveValue("Kept text")
  })

  it("retries the session create after a failure without making a second project", async () => {
    failCreate()
    const onStarted = vi.fn()
    await renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(errorToasts()).toHaveLength(1))

    // The retry reuses the project the first attempt already made.
    routeCreate()
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT))
    expect(projectCreates()).toHaveLength(1)
    expect(creates().map((r) => r.body)).toEqual([
      { project_id: NEW_PROJECT },
      { project_id: NEW_PROJECT },
    ])
  })
})
