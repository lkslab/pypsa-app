/**
 * The read-only child transcript that replaces the whole assistant panel.
 * Drives the same query harness + ScriptedEventSource rig as ChatPane and
 * useSubagentTurn's own tests.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { SubagentView } from "./SubagentView"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.instances = []
  ScriptedEventSource.script = []
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
  useWorkspaceLayout.setState({ subagentSessions: {}, activeSessions: {} })
})

type AgentSession = components["schemas"]["AgentSessionResponse"]
type AgentMessage = components["schemas"]["AgentMessageResponse"]

const session = (over: Partial<AgentSession> = {}): AgentSession => ({
  id: "child-1",
  name: "Investigate solar capacity",
  subagent_name: "network-analyst",
  parent_session_id: "parent-1",
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  monitors: [],
  live_message_id: null,
  ...over,
})

const parentSession = (over: Partial<AgentSession> = {}): AgentSession => ({
  id: "parent-1",
  name: "Main chat",
  subagent_name: null,
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T08:00:00Z",
  updated_at: "2026-08-17T08:00:00Z",
  ...over,
})

const inputEvent = (over: Partial<AgentMessage> = {}): AgentMessage => ({
  id: "e1",
  role: "event",
  parts: { version: 1, parts: [{ type: "subagent-input", input: { topic: "solar capacity" } }] },
  status: "complete",
  created_at: "2026-08-17T09:00:01Z",
  ...over,
})

const streamingMessage: AgentMessage = {
  id: "m2",
  role: "assistant",
  parts: { version: 1, parts: [] },
  status: "streaming",
  created_at: "2026-08-17T09:00:02Z",
}

const finishedMessage = (over: Partial<AgentMessage> = {}): AgentMessage => ({
  id: "m2",
  role: "assistant",
  parts: {
    version: 1,
    parts: [
      {
        type: "output",
        envelope: { output: "42 GW", error: null, requests: 3, input_tokens: 100_000, output_tokens: 75_983 },
      },
    ],
  },
  status: "complete",
  created_at: "2026-08-17T09:00:02Z",
  completed_at: "2026-08-17T09:05:02Z",
  ...over,
})

const failedMessage = (over: Partial<AgentMessage> = {}): AgentMessage => ({
  id: "m2",
  role: "assistant",
  parts: {
    version: 1,
    parts: [
      {
        type: "output",
        envelope: { output: null, error: "boom, config missing", requests: 1, input_tokens: 10, output_tokens: 5 },
      },
    ],
  },
  status: "error",
  created_at: "2026-08-17T09:00:02Z",
  completed_at: "2026-08-17T09:01:02Z",
  ...over,
})

const setup = ({
  child = session(),
  parent = parentSession(),
  messages = [],
  sessionId = "child-1",
}: {
  child?: AgentSession | null
  parent?: AgentSession | null
  messages?: AgentMessage[]
  sessionId?: string
} = {}) => {
  if (child) http.route(`/api/v1/agent/sessions/${child.id}`, child, 200)
  else http.route(`/api/v1/agent/sessions/${sessionId}`, { detail: "not found" }, 404)
  if (parent) http.route(`/api/v1/agent/sessions/${parent.id}`, parent, 200)
  http.route(`/api/v1/agent/sessions/${sessionId}/messages`, messages, 200)

  const client = testQueryClient()
  const view = render(<SubagentView sessionId={sessionId} projectId="p1" />, {
    wrapper: wrapper(client),
  })
  return { client, view }
}

describe("SubagentView header", () => {
  it("shows a ticking elapsed clock and a Stop button while running, no badge", async () => {
    setup({ child: session({ live_message_id: "m2" }), messages: [inputEvent(), streamingMessage] })

    await screen.findByText("Investigate solar capacity")
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument()
    expect(screen.queryByText(/requests/)).not.toBeInTheDocument()
    expect(screen.queryByText("Running")).toBeNull()
    expect(screen.queryByText("Failed")).toBeNull()
  })

  it("shows duration and requests/tokens once finished, no Stop button or badge", async () => {
    setup({ messages: [inputEvent(), finishedMessage()] })

    await screen.findByText("Investigate solar capacity")
    expect(await screen.findByText("3 requests / 175k tokens")).toBeInTheDocument()
    expect(screen.getByText("5m 2s")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument()
    expect(screen.queryByText("Complete")).toBeNull()
    expect(screen.queryByText("Failed")).toBeNull()
  })

  it("shows the destructive envelope error verbatim on a failed run, still no badge", async () => {
    setup({ messages: [inputEvent(), failedMessage()] })

    await screen.findByText("Investigate solar capacity")
    expect(await screen.findByText("boom, config missing")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument()
    // Settled, so the same duration/usage line as the finished state still renders.
    expect(screen.getByText("1 requests / 15 tokens")).toBeInTheDocument()
    expect(screen.queryByText("Failed")).toBeNull()
  })

  it("withholds the finished stats line until the child's own messages have loaded", async () => {
    // The session fetch can resolve before the messages fetch does - delay the
    // latter by hand so both requests land in flight at once, like the real ones.
    let resolveMessages: (() => void) | undefined
    const pending = new Promise<void>((resolve) => {
      resolveMessages = resolve
    })
    const stubbed = globalThis.fetch
    http.route("/api/v1/agent/sessions/child-1", session(), 200)
    http.route("/api/v1/agent/sessions/parent-1", parentSession(), 200)
    http.route("/api/v1/agent/sessions/child-1/messages", [inputEvent(), finishedMessage()], 200)
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.url
        if (url.includes("/messages")) await pending
        return stubbed(input as string, init)
      }),
    )

    const client = testQueryClient()
    const { container } = render(<SubagentView sessionId="child-1" projectId="p1" />, {
      wrapper: wrapper(client),
    })

    // Neither the session query nor the messages query has settled the panel yet.
    expect(container).toBeEmptyDOMElement()

    resolveMessages?.()
    await waitFor(() => expect(screen.queryByText(/requests/)).toBeInTheDocument())
    expect(screen.getByText("Investigate solar capacity")).toBeInTheDocument()
  })
})

describe("SubagentView body", () => {
  it("renders the dispatch input as an event row", async () => {
    setup({ messages: [inputEvent(), finishedMessage()] })

    expect(await screen.findByText(/topic: solar capacity/)).toBeInTheDocument()
  })

  it("folds the output card's fields until toggled", async () => {
    setup({
      messages: [
        inputEvent(),
        finishedMessage({
          parts: {
            version: 1,
            parts: [
              {
                type: "output",
                envelope: {
                  output: { summary: "Explored 3 configs", detail: "no issues found" },
                  error: null,
                  requests: 1,
                  input_tokens: 1,
                  output_tokens: 1,
                },
              },
            ],
          },
        }),
      ],
    })

    expect(await screen.findByText("Explored 3 configs")).toBeInTheDocument()
    expect(screen.queryByText(/detail: no issues found/)).not.toBeInTheDocument()
  })

  it("renders the live streamed parts exactly as ChatPane does while running", async () => {
    ScriptedEventSource.script = [["text-delta", { delta: "Checking the network…" }]]
    setup({ child: session({ live_message_id: "m2" }), messages: [inputEvent(), streamingMessage] })

    expect(await screen.findByText("Checking the network…")).toBeInTheDocument()
  })

  it("surfaces a live stream error through the same status mapping ChatPane uses", async () => {
    ScriptedEventSource.script = [["error", { message: "boom live" }]]
    setup({ child: session({ live_message_id: "m2" }), messages: [inputEvent(), streamingMessage] })

    expect(await screen.findByText("boom live")).toBeInTheDocument()
  })
})

describe("SubagentView footer", () => {
  it("names the parent in the read-only footer line", async () => {
    setup({ messages: [inputEvent(), finishedMessage()] })

    expect(
      await screen.findByText("Read-only transcript. The brief was delivered to Main chat."),
    ).toBeInTheDocument()
  })
})

describe("SubagentView navigation", () => {
  it("Back closes the subagent pointer when the parent is a normal top-level session", async () => {
    useWorkspaceLayout.setState({ subagentSessions: { p1: "child-1" }, activeSessions: {} })
    setup({ messages: [inputEvent(), finishedMessage()] })

    await screen.findByText("Investigate solar capacity")
    screen.getByRole("button", { name: "Back" }).click()

    await waitFor(() => expect(useWorkspaceLayout.getState().subagentSessions.p1).toBeUndefined())
  })

  it("at depth two shows one breadcrumb naming the mid parent, and Back opens it", async () => {
    const mid = parentSession({ id: "mid-1", name: "Mid orchestrator", subagent_name: "orchestrator" })
    const leaf = session({ id: "child-2", name: "Leaf task", parent_session_id: "mid-1" })
    useWorkspaceLayout.setState({ subagentSessions: { p1: "child-2" }, activeSessions: {} })
    setup({ child: leaf, parent: mid, messages: [], sessionId: "child-2" })
    http.route("/api/v1/agent/sessions/child-2/messages", [inputEvent({ id: "e2" }), finishedMessage()], 200)

    await screen.findByText("Leaf task")
    // One breadcrumb link naming the mid parent, shown before the current name.
    const crumb = await screen.findByRole("button", { name: "Mid orchestrator" })
    expect(crumb).toBeInTheDocument()

    screen.getByRole("button", { name: "Back" }).click()

    await waitFor(() => expect(useWorkspaceLayout.getState().subagentSessions.p1).toBe("mid-1"))
  })
})

describe("SubagentView deleted parent", () => {
  it("closes the subagent pointer on a 404 for the child session itself", async () => {
    useWorkspaceLayout.setState({ subagentSessions: { p1: "child-1" }, activeSessions: {} })
    setup({ child: null })

    await waitFor(() => expect(useWorkspaceLayout.getState().subagentSessions.p1).toBeUndefined())
  })

  it("closes the subagent pointer on a non-404 failure too, instead of a blank back-less panel", async () => {
    useWorkspaceLayout.setState({ subagentSessions: { p1: "child-1" }, activeSessions: {} })
    http.route("/api/v1/agent/sessions/child-1", { detail: "boom" }, 500)
    http.route("/api/v1/agent/sessions/child-1/messages", [], 200)

    const client = testQueryClient()
    render(<SubagentView sessionId="child-1" projectId="p1" />, { wrapper: wrapper(client) })

    await waitFor(() => expect(useWorkspaceLayout.getState().subagentSessions.p1).toBeUndefined())
  })
})
