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
import { clearChatDraft, newChatDraftKey, peekChatDraft, sessionDraftKey } from "./drafts"
import { useActiveSessions } from "./sessions"
import { useTabStore, type TabEntry } from "@/workspace"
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
const failPost = () => http.route("/api/v1/agent/sessions/s9/messages", { detail: "boom" }, 500)

/** Seeds two groups: a report focused on the right, a network open on the left. */
function seedTwoGroups() {
  const entry = (desc: TabEntry["desc"], key: string): TabEntry => ({
    key,
    desc,
    state: { fields: {}, scratch: {} },
  })
  const network = entry({ kind: "network", path: "a.nc", projectId: PROJECT }, "network:a.nc")
  const report = entry({ kind: "report", reportId: REPORT_ID, projectId: PROJECT }, "report:r1")
  useTabStore.setState({
    activeProjectId: PROJECT,
    projects: {
      [PROJECT]: {
        groups: [
          { id: "g1", entries: [network], activeKey: network.key },
          { id: "g2", entries: [report], activeKey: report.key },
        ],
        focusedGroupId: "g2",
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
  http.route("/api/v1/agent/topics", [])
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
    expect(posts().map((r) => r.body)).toEqual([
      { content: "First question", context: { focused: null, open: [] } },
    ])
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

  describe("study topics", () => {
    const TOPICS: components["schemas"]["TopicTile"][] = [
      { id: "alpha", title: "Alpha topic", question: "What is alpha?" },
      { id: "beta", title: "Beta topic", question: "What is beta?" },
    ]
    const topicRequests = () => http.requests.filter((r) => r.path === "/api/v1/agent/topics")
    const tile = (name: string) => screen.findByRole("button", { name })

    beforeEach(() => {
      http.route("/api/v1/agent/topics", TOPICS)
      clearChatDraft(newChatDraftKey(PROJECT))
    })

    it("renders a tile per topic with the question as its tooltip, and asks for the project's topics", async () => {
      await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

      const group = await screen.findByRole("group", { name: "Study topics" })
      expect(group).toBeTruthy()
      expect(await tile("Alpha topic")).toHaveAttribute("title", "What is alpha?")
      expect(await tile("Beta topic")).toHaveAttribute("aria-pressed", "false")
      expect(topicRequests()[0].url).toContain(`project_id=${PROJECT}`)
    })

    it("omits the project id on the landing", async () => {
      await renderComposer({ onStarted: vi.fn() })
      await tile("Alpha topic")
      expect(topicRequests()[0].url).not.toContain("project_id")
    })

    it("picks one tile at a time, refocuses the composer, and clears on a second click", async () => {
      await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })
      const box = screen.getByPlaceholderText(/ask/i)

      await userEvent.click(await tile("Alpha topic"))
      expect(await tile("Alpha topic")).toHaveAttribute("aria-pressed", "true")
      expect(box).toHaveFocus()

      box.blur()
      await userEvent.click(await tile("Beta topic"))
      expect(await tile("Alpha topic")).toHaveAttribute("aria-pressed", "false")
      expect(await tile("Beta topic")).toHaveAttribute("aria-pressed", "true")
      expect(box).toHaveFocus()

      await userEvent.click(await tile("Beta topic"))
      expect(await tile("Beta topic")).toHaveAttribute("aria-pressed", "false")
    })

    it("sends a picked topic with no text as an empty first message", async () => {
      const onStarted = vi.fn()
      await renderComposer({ projectId: PROJECT, onStarted })

      await userEvent.click(await tile("Alpha topic"))
      await userEvent.click(screen.getByRole("button", { name: "Send" }))

      await waitFor(() => expect(onStarted).toHaveBeenCalledWith(PROJECT))
      expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT, topic: "alpha" }])
      expect(posts().map((r) => r.body)).toEqual([
        { content: "", context: { focused: null, open: [] } },
      ])
    })

    it("carries both the topic and the typed text", async () => {
      const onStarted = vi.fn()
      await renderComposer({ projectId: PROJECT, onStarted })

      await userEvent.click(await tile("Alpha topic"))
      await userEvent.type(screen.getByPlaceholderText(/ask/i), "Focus on Germany")
      await userEvent.click(screen.getByRole("button", { name: "Send" }))

      await waitFor(() => expect(onStarted).toHaveBeenCalledWith(PROJECT))
      expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT, topic: "alpha" }])
      expect(posts().map((r) => (r.body as { content: string }).content)).toEqual([
        "Focus on Germany",
      ])
    })

    it("sends no topic key without a pick, and blocks an empty send", async () => {
      const onStarted = vi.fn()
      await renderComposer({ projectId: PROJECT, onStarted })
      await tile("Alpha topic")
      expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()

      await userEvent.type(screen.getByPlaceholderText(/ask/i), "Hi")
      await userEvent.click(screen.getByRole("button", { name: "Send" }))

      await waitFor(() => expect(onStarted).toHaveBeenCalled())
      expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT }])
    })

    it("renders no panel when there are no topics", async () => {
      http.route("/api/v1/agent/topics", [])
      await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

      await waitFor(() => expect(topicRequests()).toHaveLength(1))
      expect(screen.queryByRole("group", { name: "Study topics" })).toBeNull()
    })
  })

  it("posts the on-screen context with the first message and creates the session without a report id", async () => {
    seedTwoGroups()
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.queryByRole("button", { name: /unbind report/i })).toBeNull()
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(posts()).toHaveLength(1))
    expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT }])
    expect(posts()[0].body).toMatchObject({
      content: expect.stringContaining("Hello"),
      context: {
        focused: { kind: "report", id: REPORT_ID },
        open: [{ kind: "network", id: "a.nc" }],
      },
    })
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
