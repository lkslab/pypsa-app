/**
 * One conversation end to end. Covers the composer and every way a turn can
 * render (markdown, tool calls, streaming, stopped, failed). The pane is the
 * only seam the chat components are tested through.
 */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { QueryClient } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MessagePart } from "@/lib/api/client"
import { keys } from "@/lib/api/queries"
import { AuthProvider } from "@/stores/auth-provider"
import { clearChatDraft, sessionDraftKey } from "@/stores/chat-drafts"
import { useTabStore } from "@/stores/tabs"
import type { components } from "@/lib/api/schema"
import {
  LIST_META,
  ME,
  RUN,
  recordInvalidations,
  stubClipboard,
  stubFetch,
  testQueryClient,
  VERSION,
  wrapper,
  type FetchStub,
  type RecordedRequest,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { ChatPane } from "./ChatPane"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub
let restoreClipboard: (() => void) | undefined

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.instances = []
  ScriptedEventSource.script = []
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
  useTabStore.setState({ projects: {}, activeProjectId: null })
  restoreClipboard?.()
  restoreClipboard = undefined
  // The draft stash outlives the pane, so tests sharing session s1 must not inherit text.
  clearChatDraft(sessionDraftKey("s1"))
  // The monitor card persists its collapse toggle per session, so a test that
  // collapses it must not leave the key set for the next one.
  localStorage.clear()
})

const MESSAGES_PATH = "/api/v1/agent/sessions/s1/messages"

/** A tool-call part as the backend's `part` event carries it, still without a result. */
const toolCall = (id: string, name: string, args: Record<string, unknown> = {}): MessagePart => ({
  type: "tool-call",
  id,
  name,
  args,
  summary: "",
})

const isSend = (r: RecordedRequest) => r.method === "POST" && r.path === MESSAGES_PATH

const messageGets = () =>
  http.requests.filter((r) => r.method === "GET" && r.path === MESSAGES_PATH).length

/** Holds one path's (optionally one method's) response back so its pending state is observable. */
const holdBack = (path: string, ms = 150, method?: string) => {
  const inner = globalThis.fetch
  vi.stubGlobal("fetch", async (input: Request | string, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.url
    const requestMethod = (typeof input === "string" ? init?.method : input.method) ?? "GET"
    if (
      new URL(url, "http://localhost").pathname === path &&
      (!method || requestMethod.toUpperCase() === method)
    ) {
      await new Promise((resolve) => setTimeout(resolve, ms))
    }
    return inner(input, init)
  })
}

type AgentMessage = components["schemas"]["AgentMessageResponse"]
type AgentSession = components["schemas"]["AgentSessionResponse"]
type TestMessage = AgentMessage

interface SetupOptions {
  messages?: TestMessage[]
  sessions?: AgentSession[]
  runs?: components["schemas"]["RunResponse"][]
  agentModels?: string[]
  fill?: boolean
  projectId?: string
  initialMessage?: { content: string }
  onInitialSent?: () => void
  queuedMessage?: { content: string }
  onQueuedSent?: () => void
  permissions?: string[]
  /** A query client to share with an earlier render, as the app's one pane remount does. */
  client?: QueryClient
  agent?: "ready" | "unconfigured"
}

const session = (over: Partial<AgentSession> = {}): AgentSession => ({
  id: "s1",
  name: "chat",
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  monitors: [],
  live_message_id: null,
  ...over,
})

const SESSION_PATH = "/api/v1/agent/sessions/s1"

const setup = ({
  messages = [],
  sessions,
  runs,
  agentModels = [],
  fill,
  projectId = "p1",
  initialMessage,
  onInitialSent,
  queuedMessage,
  onQueuedSent,
  permissions,
  client: shared,
  agent = "ready",
}: SetupOptions = {}) => {
  http.route("/api/v1/version/", { ...VERSION, agent, agent_models: agentModels })
  http.route("/api/v1/auth/me", permissions ? { ...ME, permissions } : ME)
  // `sessions` historically held the whole list; every caller passes at most
  // one entry for "s1" (or none, meaning the default). The session-detail
  // route - not the list - is what ChatPane itself reads. Absent an explicit
  // `sessions` override, default `live_message_id` to a streaming fixture
  // message already in `messages` - the session's own field is the pane's
  // primary turn-discovery path (scanning messages for a streaming row is
  // only its remount fallback), so a caller putting a "streaming" message in
  // the fixture still gets the session saying so.
  const defaultLiveId = messages.find((m) => m.role === "assistant" && m.status === "streaming")?.id ?? null
  const current = sessions?.find((s) => s.id === "s1") ?? sessions?.[0] ?? session({ live_message_id: defaultLiveId })
  http.route(SESSION_PATH, current, 200)
  http.route("/api/v1/runs/", { data: runs ?? [], meta: LIST_META })
  http.route(MESSAGES_PATH, messages, 200)

  const client = shared ?? testQueryClient()
  const Wrapper = wrapper(client)
  const view = render(
    <Wrapper>
      <AuthProvider>
        <ChatPane
          sessionId="s1"
          projectId={projectId}
          fill={fill}
          initialMessage={initialMessage}
          onInitialSent={onInitialSent}
          queuedMessage={queuedMessage}
          onQueuedSent={onQueuedSent}
        />
      </AuthProvider>
    </Wrapper>,
  )
  return { client, view, Wrapper }
}

describe("ChatPane", () => {
  it("shows the composer for the session it was given", async () => {
    setup()
    expect(await screen.findByPlaceholderText(/ask/i)).toBeTruthy()
  })
})

describe("ChatPane composer", () => {
  const sendBodies = () => http.requests.filter(isSend).map((r) => r.body)

  it("sends the text alone: no skill rides along, a slash is just text", async () => {
    setup({ sessions: [session({ skills: ["study"], study_type: "storage-dispatch" })] })
    const box = await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByRole("button", { name: /Study/ })).toBeNull()
    expect(screen.queryByRole("button", { name: /Playground/ })).toBeNull()
    expect(document.querySelector('[data-slot="study-type-chip"]')).toBeNull()
    await userEvent.type(box, "/study Model Germany")
    expect(screen.queryByRole("listbox")).toBeNull()
    http.reply({ message_id: "m9" })
    await userEvent.keyboard("{Enter}")
    await waitFor(() => expect(sendBodies()).toEqual([{ content: "/study Model Germany" }]))
  })

  it("refuses an empty send", async () => {
    setup()
    await screen.findByPlaceholderText(/ask/i)
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
  })

  it("keeps the text when the send fails", async () => {
    setup()
    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    await userEvent.type(box, "Model Germany")
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    await waitFor(() => expect(box).toBeEnabled())
    expect(box).toHaveValue("Model Germany")
  })
})

const assistantMessage = (overrides: Partial<TestMessage> = {}): TestMessage => ({
  id: "m2",
  role: "assistant",
  parts: { version: 1, parts: [] },
  status: "complete",
  created_at: "2026-08-17T09:30:00Z",
  ...overrides,
})

const userMessage = (text: string, overrides: Partial<TestMessage> = {}): TestMessage => ({
  id: "m1",
  role: "user",
  parts: { version: 1, parts: [{ type: "text", text }] },
  status: "complete",
  created_at: "2026-08-17T09:29:00Z",
  ...overrides,
})

const eventMessage = (overrides: Partial<TestMessage> = {}): TestMessage => ({
  id: "e1",
  role: "event",
  parts: { version: 1, parts: [{ type: "text", text: "Run finished" }] },
  status: "complete",
  created_at: "2026-08-17T09:29:30Z",
  ...overrides,
})

describe("ChatPane question cards", () => {
  const question: MessagePart = {
    type: "question",
    id: "c1",
    key: "sectors",
    position: 4,
    total: 14,
    question: "Which sectors does the study couple?",
    kind: "single",
    options: [
      { value: "all", label: "All sectors coupled", detail: "", default: true },
      { value: "electricity", label: "Electricity only", detail: "", default: false },
    ],
    presets: [],
    fields: [],
    unit: null,
    hint: null,
  }
  const cardReply = () =>
    setup({
      messages: [
        userMessage("Spain?"),
        assistantMessage({ parts: { version: 1, parts: [{ type: "text", text: "First, the sectors." }, question] } }),
      ],
    })

  it("posts a chosen option as an answer-only message and arms its turn", async () => {
    cardReply()
    const row = await screen.findByRole("button", { name: /Electricity only/ })
    http.reply({ message_id: "m-next" })
    await userEvent.click(row)

    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.filter(isSend)[0].body).toEqual({
      content: "",
      answers: [{ question_id: "c1", values: ["electricity"] }],
    })
    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
  })

  it("sends a typed reply as that card's answer, with the card's placeholder up", async () => {
    cardReply()
    const box = await screen.findByPlaceholderText("Your answer, in your own words…")
    http.reply({ message_id: "m-next" })
    await userEvent.type(box, "Heat plus industry{Enter}")

    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.filter(isSend)[0].body).toEqual({
      content: "Heat plus industry",
      answers: [{ question_id: "c1", values: [] }],
    })
  })

  const carriers: MessagePart = {
    ...question,
    id: "c2",
    key: "carriers",
    position: 5,
    question: "Which technology is the study about?",
    options: [
      { value: "h2", label: "Hydrogen", detail: "", default: false },
      { value: "none", label: "None in particular", detail: "", default: false },
    ],
  }
  const batchReply = () =>
    setup({
      messages: [
        userMessage("Spain?"),
        assistantMessage({ parts: { version: 1, parts: [{ type: "text", text: "Two things." }, question, carriers] } }),
      ],
    })

  it("keeps a batch's picks on the cards, a card's default among them from the start, and sends them together", async () => {
    batchReply()
    const send = await screen.findByRole("button", { name: /Send answers/ })
    expect(send).toBeDisabled()
    expect(screen.getByText("1 of 2 picked · or type below for the rest.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /All sectors coupled/ })).toHaveAttribute("aria-pressed", "true")

    await userEvent.click(screen.getByRole("button", { name: /Electricity only/ }))
    expect(http.requests.filter(isSend)).toHaveLength(0)
    expect(screen.getByRole("button", { name: /Electricity only/ })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("button", { name: /All sectors coupled/ })).toHaveAttribute("aria-pressed", "false")
    expect(send).toBeDisabled()
    await userEvent.click(screen.getByRole("button", { name: /Hydrogen/ }))
    expect(screen.getByText("All picked.")).toBeInTheDocument()

    http.reply({ message_id: "m-next" })
    await userEvent.click(send)
    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.filter(isSend)[0].body).toEqual({
      content: "",
      answers: [
        { question_id: "c1", values: ["electricity"] },
        { question_id: "c2", values: ["h2"] },
      ],
    })
  })

  it("sends a batch's defaults as they stand once the rest is picked", async () => {
    batchReply()
    const send = await screen.findByRole("button", { name: /Send answers/ })
    await userEvent.click(screen.getByRole("button", { name: /Hydrogen/ }))
    expect(send).toBeEnabled()

    http.reply({ message_id: "m-next" })
    await userEvent.click(send)
    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.filter(isSend)[0].body).toEqual({
      content: "",
      answers: [
        { question_id: "c1", values: ["all"] },
        { question_id: "c2", values: ["h2"] },
      ],
    })
  })

  it("leaves a card's untouched default to a typed reply", async () => {
    batchReply()
    const box = await screen.findByPlaceholderText("Your answers, or the rest in your own words…")
    http.reply({ message_id: "m-next" })
    await userEvent.type(box, "All sectors, hydrogen{Enter}")

    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.filter(isSend)[0].body).toEqual({
      content: "All sectors, hydrogen",
      answers: [
        { question_id: "c1", values: [] },
        { question_id: "c2", values: [] },
      ],
    })
  })

  it("sends a typed reply with the batch's picks, the text answering the rest", async () => {
    batchReply()
    await userEvent.click(await screen.findByRole("button", { name: /Electricity only/ }))
    const box = screen.getByPlaceholderText("Your answers, or the rest in your own words…")
    http.reply({ message_id: "m-next" })
    await userEvent.type(box, "Hydrogen and ammonia{Enter}")

    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.filter(isSend)[0].body).toEqual({
      content: "Hydrogen and ammonia",
      answers: [
        { question_id: "c1", values: ["electricity"] },
        { question_id: "c2", values: [] },
      ],
    })
  })

  it("shows the answered card compacted and no bubble for the answer row", async () => {
    const { view } = setup({
      messages: [
        userMessage("Spain?"),
        assistantMessage({ parts: { version: 1, parts: [question] } }),
        userMessage("", {
          id: "m3",
          parts: { version: 1, parts: [{ type: "answer", question_id: "c1", key: "sectors", values: ["electricity"] }] },
          created_at: "2026-08-17T09:31:00Z",
        }),
        assistantMessage({ id: "m4", parts: { version: 1, parts: [{ type: "text", text: "Written." }] }, created_at: "2026-08-17T09:32:00Z" }),
      ],
    })

    expect(await screen.findByText("Written.")).toBeInTheDocument()
    expect(screen.getByText("Electricity only")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /All sectors/ })).not.toBeInTheDocument()
    expect(view.container.querySelectorAll('[data-from="user"]')).toHaveLength(1)
    expect(screen.getByPlaceholderText("Ask about your networks…")).toBeInTheDocument()
  })
})

describe("ChatPane first message", () => {
  const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
  const tabsOf = () => useTabStore.getState().projects[PROJECT_ID]?.groups[0].entries.map((e) => e.desc) ?? []

  const project = () =>
    useTabStore.setState({
      activeProjectId: PROJECT_ID,
      projects: { [PROJECT_ID]: { groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" } },
    })

  it("leaves the tabs alone when the first message is sent", async () => {
    // The chat keeps the frame to itself until a board gains a figure or the
    // reader opens a tab; the Context tab is no longer forced open here.
    project()
    http.route(MESSAGES_PATH, { message_id: "m9" }, 202)
    setup({ projectId: PROJECT_ID, initialMessage: { content: "Model Europe" } })

    await waitFor(() => expect(http.requests.find(isSend)?.body).toEqual({ content: "Model Europe" }))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(tabsOf()).toEqual([])
  })

  it("attaches to the turn when the pane remounts while its first message is in flight", async () => {
    // A tab opening beside the chat moves it to another tree, so the pane that
    // sent may be unmounted before the server answers; the next one must still
    // find the turn.
    project()
    holdBack(MESSAGES_PATH, 150, "POST")
    const first = setup({ projectId: PROJECT_ID, initialMessage: { content: "Model Europe" } })
    // Routes are per path, so this answers both the held-back send and the
    // messages list the next mount reads; setup's own list route is replaced.
    await screen.findByPlaceholderText(/ask/i)
    // The send is in flight (held back) and the pane goes before it lands.
    first.view.unmount()
    expect(ScriptedEventSource.instances).toEqual([])

    setup({ projectId: PROJECT_ID, client: first.client })
    // Set after the second mount, whose setup registers its own routes: the
    // held-back send gets its id, and from here the server reports the turn
    // as the session's live one.
    http.route(MESSAGES_PATH, (r: RecordedRequest) => (r.method === "POST" ? { message_id: "m9" } : []), 200)
    http.route(SESSION_PATH, session({ live_message_id: "m9" }), 200)

    await waitFor(() => expect(http.requests.find(isSend)?.body).toEqual({ content: "Model Europe" }))
    await waitFor(() =>
      expect(ScriptedEventSource.instances.some((s) => s.url.includes("message=m9"))).toBe(true),
    )
  })

  it("leaves the tabs alone on a later message", async () => {
    project()
    http.route(MESSAGES_PATH, { message_id: "m9" }, 202)
    setup({ projectId: PROJECT_ID, messages: [userMessage("Earlier"), assistantMessage()] })

    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "And now{Enter}")

    await waitFor(() => expect(http.requests.find(isSend)?.body).toEqual({ content: "And now" }))
    expect(tabsOf()).toEqual([])
  })

  it("opens nothing for a session outside a project", async () => {
    http.route(MESSAGES_PATH, { message_id: "m9" }, 202)
    setup({ initialMessage: { content: "Hello" } })

    await waitFor(() => expect(http.requests.find(isSend)).toBeTruthy())
    expect(useTabStore.getState().projects).toEqual({})
  })
})

describe("ChatPane markdown", () => {
  it("renders a table and a fenced code block from a persisted text part", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [
              {
                type: "text",
                text: "| Carrier | GW |\n| --- | --- |\n| solar | 12 |\n\n```python\nn.statistics()\n```\n",
              },
            ],
          },
        }),
      ],
    })

    const table = await screen.findByRole("table")
    expect(table.textContent).toContain("solar")
    const code = await screen.findByText(/n\.statistics\(\)/)
    expect(code.closest("pre")).not.toBeNull()
  })

  it("gives a fenced code block a language label and a copy control but no download", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "```python\nn.statistics()\n```\n" }],
          },
        }),
      ],
    })

    const header = await screen.findByText("python")
    expect(header.closest('[data-streamdown="code-block-header"]')).not.toBeNull()
    await waitFor(() =>
      expect(document.querySelector('[data-streamdown="code-block-copy-button"]')).not.toBeNull(),
    )
    expect(document.querySelector('[data-streamdown="code-block-download-button"]')).toBeNull()
  })
})

describe("ChatPane turn header", () => {
  it("heads the assistant turn with the logo alone and leaves the user turn bare", async () => {
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
        }),
      ],
    })

    expect(await screen.findByText("Two networks.")).toBeTruthy()

    const turns = Array.from(document.querySelectorAll('[data-slot="ai-message"]'))
    expect(turns.some((t) => t.textContent?.includes("Assistant"))).toBe(false)
    const user = turns.find((t) => t.getAttribute("data-from") === "user")!
    const assistant = turns.find((t) => t.getAttribute("data-from") === "assistant")!
    expect(assistant.querySelector('[data-slot="logo-bars"]')).not.toBeNull()
    expect(user.querySelector('[data-slot="logo-bars"]')).toBeNull()
    expect(user.querySelector('[data-slot="ai-message-content"]')).toHaveClass("bg-primary/10")
  })
})

describe("ChatPane tool calls", () => {
  const toolMessage = assistantMessage({
    parts: {
      version: 1,
      parts: [
        {
          type: "tool-call",
          id: "t1",
          name: "list_networks",
          args: { limit: 5 },
          summary: "3 networks",
        },
      ],
    },
  })

  const twoToolMessage = (overrides: Record<string, unknown> = {}) =>
    assistantMessage({
      parts: {
        version: 1,
        parts: [
          { type: "text", text: "Two networks." },
          {
            type: "tool-call",
            id: "t1",
            name: "list_networks",
            args: { limit: 5 },
            summary: "3 networks",
          },
          {
            type: "tool-call",
            id: "t2",
            name: "get_statistics",
            args: { metric: "capacity" },
            summary: "12 GW",
          },
        ],
      },
      ...overrides,
    })

  it("folds tool calls away until the group and the call are opened", async () => {
    setup({ messages: [toolMessage] })

    const group = await screen.findByText("Tools used (1)")
    expect(screen.queryByText("list_networks")).toBeNull()

    await userEvent.click(group)
    const entry = await screen.findByText("list_networks")
    expect(screen.queryByText(/"limit": 5/)).toBeNull()

    await userEvent.click(entry)
    expect(await screen.findByText(/"limit": 5/)).toBeTruthy()
    expect(screen.getByText("3 networks")).toBeTruthy()
  })

  it("renders each open call as a task step", async () => {
    setup({ messages: [twoToolMessage()] })

    await userEvent.click(await screen.findByText("Tools used (2)"))
    await screen.findByText("list_networks")
    expect(document.querySelectorAll('[data-slot="ai-task-item"]').length).toBe(2)
  })

  it("gathers every call of a turn into one collapsed group", async () => {
    setup({ messages: [twoToolMessage()] })

    expect(await screen.findByText("Tools used (2)")).toBeTruthy()
    expect(screen.queryByText(/arguments/i)).toBeNull()
  })

  it("lists both calls once the group is open and their arguments once a call is", async () => {
    setup({ messages: [twoToolMessage()] })

    await userEvent.click(await screen.findByText("Tools used (2)"))
    expect(await screen.findByText("list_networks")).toBeTruthy()
    expect(screen.getByText("get_statistics")).toBeTruthy()

    await userEvent.click(screen.getByText("get_statistics"))
    expect(await screen.findByText(/"metric": "capacity"/)).toBeTruthy()
    expect(screen.queryByText(/"limit": 5/)).toBeNull()
  })

  it("counts the streamed calls in the tools group while the turn is still streaming", async () => {
    ScriptedEventSource.script = [
      { event: "part", index: 0, part: toolCall("t1", "list_networks", { limit: 5 }) },
      { event: "part", index: 1, part: toolCall("t2", "get_statistics", { metric: "capacity" }) },
    ]
    setup({ messages: [streamingMessage] })

    await screen.findByText("Tools used (2)")
    // The group stays collapsed, so the arguments are a click away.
    expect(screen.queryByText(/"limit": 5/)).toBeNull()
  })

})

/** A message left mid-stream is resumed on mount, which is the cheapest way to
 * put the page in the state a freshly sent turn reaches. */
const streamingMessage = assistantMessage({ id: "m2", status: "streaming" })

describe("ChatPane live turn", () => {
  const logo = () => document.querySelector('[data-slot="thinking-logo"]')!

  it("pulses the logo until the turn has something to show, then spins it once", async () => {
    setup({ messages: [streamingMessage] })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()

    act(() => ScriptedEventSource.instances[0].emit({ event: "text-delta", delta: "Two networks." }))
    // The text and the spin start together.
    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.queryByRole("status", { name: "Thinking" })).toBeNull()
    expect(logo()).toHaveClass("animate-logo-spin")

    fireEvent.animationEnd(logo())
    expect(logo()).not.toHaveClass("animate-logo-spin")
  })

  it("finishes the spin after the turn hands over to its persisted row", async () => {
    setup({ messages: [streamingMessage] })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))

    http.route(
      MESSAGES_PATH,
      [assistantMessage({ id: "m2", parts: { version: 1, parts: [{ type: "text", text: "Done." }] } })],
      200,
    )
    act(() => {
      ScriptedEventSource.instances[0].emit({ event: "text-delta", delta: "Done." })
      ScriptedEventSource.instances[0].emit({ event: "done", outcome: "complete" })
    })
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull())
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })

    // Still mid-spin, a remount would have snapped it to rest.
    expect(logo()).toHaveClass("animate-logo-spin")
    fireEvent.animationEnd(logo())
    expect(logo()).not.toHaveClass("animate-logo-spin")
  })

  it("keeps pulsing through tool calls alone", async () => {
    setup({ messages: [streamingMessage] })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))

    act(() =>
      ScriptedEventSource.instances[0].emit({ event: "part", index: 0, part: toolCall("t1", "list_networks") }),
    )
    await screen.findByText("Tools used (1)")
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()
    expect(document.querySelector('[data-slot="thinking-pulse"]')).not.toBeNull()
    expect(logo()).not.toHaveClass("animate-logo-spin")
  })

  it("treats a queued reply as the live turn, attaching to it from the messages fallback", async () => {
    // The session detail names no live turn, so the pane finds the queued row itself.
    setup({
      messages: [userMessage("hi"), assistantMessage({ id: "m5", status: "queued" })],
      sessions: [session({ live_message_id: null })],
    })

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    expect(ScriptedEventSource.instances[0].url).toContain("message=m5")
    expect(await screen.findByRole("button", { name: "Stop" })).toBeTruthy()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()
  })

  it("offers a stop control while streaming and cancels the session with it", async () => {
    ScriptedEventSource.script = [{ event: "text-delta", delta: "Looking" }]
    setup({ messages: [userMessage("hi"), streamingMessage] })

    const stop = await screen.findByRole("button", { name: "Stop" })
    await userEvent.click(stop)

    await waitFor(() =>
      expect(
        http.requests.some(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/cancel",
        ),
      ).toBe(true),
    )
  })

  it("hands an interrupted live turn over and shows it as interrupted", async () => {
    ScriptedEventSource.script = [
      { event: "text-delta", delta: "Looking" },
      { event: "done", outcome: "interrupted" },
    ]
    http.route(
      MESSAGES_PATH,
      [
        userMessage("hi"),
        assistantMessage({
          id: "m2",
          status: "interrupted",
          parts: { version: 1, parts: [{ type: "text", text: "Looking" }] },
        }),
      ],
      200,
    )
    setup({ messages: [userMessage("hi"), streamingMessage] })

    expect(await screen.findByText(/interrupted before it finished/i)).toBeTruthy()
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull())
  })

  it("clears a live turn the server answers it could not cancel", async () => {
    ScriptedEventSource.script = [{ event: "text-delta", delta: "Looking" }]
    setup({ messages: [userMessage("hi"), streamingMessage] })

    const stop = await screen.findByRole("button", { name: "Stop" })
    const before = messageGets()
    http.reply({ cancelled: false })
    http.route(
      MESSAGES_PATH,
      [
        userMessage("hi"),
        assistantMessage({
          id: "m2",
          status: "interrupted",
          parts: { version: 1, parts: [{ type: "text", text: "Looking" }] },
        }),
      ],
      200,
    )
    await userEvent.click(stop)

    await waitFor(() => expect(messageGets()).toBeGreaterThan(before))
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull())
    expect(await screen.findByRole("button", { name: "Send" })).toBeTruthy()
    expect(await screen.findByText(/interrupted before it finished/i)).toBeTruthy()
  })
})

describe("ChatPane persisted turn states", () => {
  it("keeps the stopped treatment on a cancelled message after a reload", async () => {
    setup({
      messages: [
        assistantMessage({
          status: "cancelled",
          parts: { version: 1, parts: [{ type: "text", text: "Half an answer" }] },
        }),
      ],
    })

    expect(await screen.findByText("Half an answer")).toBeTruthy()
    expect(screen.getByText("Stopped")).toBeTruthy()
  })

  const REGENERATE_PATH = (id: string) => `${MESSAGES_PATH}/${id}/regenerate`
  const isRegenerate = (id: string) => (r: RecordedRequest) =>
    r.method === "POST" && r.path === REGENERATE_PATH(id)

  it("retries a failed last reply through regenerate, never re-posting the user text", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          status: "error",
          parts: { version: 1, parts: [{ type: "text", text: "I started to" }] },
        }),
      ],
    })

    expect(await screen.findByText(/something went wrong/i)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
    expect(http.requests.some(isSend)).toBe(false)
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
  })

  it("gives no Retry to a failed reply that is not the last", async () => {
    setup({
      messages: [
        userMessage("First question", { id: "u1" }),
        assistantMessage({ id: "a1", status: "error" }),
        userMessage("Second question", { id: "u2" }),
        assistantMessage({
          id: "a2",
          parts: { version: 1, parts: [{ type: "text", text: "Second answer" }] },
        }),
      ],
    })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    expect(screen.getByText(/something went wrong/i)).toBeTruthy()
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
  })

  it("retries an interrupted last reply through regenerate", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Optimise the grid"),
        assistantMessage({
          status: "interrupted",
          parts: { version: 1, parts: [{ type: "text", text: "Working on it" }] },
        }),
      ],
    })

    expect(await screen.findByText(/interrupted before it finished/i)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
    expect(http.requests.some(isSend)).toBe(false)
  })

  it("retries an interrupted resume turn too", async () => {
    http.route(REGENERATE_PATH("a2"), { message_id: "a3" }, 200)
    setup({
      messages: [eventMessage(), assistantMessage({ id: "a2", status: "interrupted" })],
    })

    await userEvent.click(await screen.findByRole("button", { name: /retry/i }))
    await waitFor(() => expect(http.requests.some(isRegenerate("a2"))).toBe(true))
  })

  it("shows Retry on a cancelled last reply, wired to regenerate", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Go"),
        assistantMessage({
          status: "cancelled",
          parts: { version: 1, parts: [{ type: "text", text: "Half an answer" }] },
        }),
      ],
    })

    expect(await screen.findByText("Stopped")).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))
    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
  })
})

describe("ChatPane regenerate and versions", () => {
  const REGENERATE = `${MESSAGES_PATH}/a2/regenerate`
  const ACTIVE = `${MESSAGES_PATH}/a2/active-version`
  const reply = (id: string, text: string, over: Partial<TestMessage> = {}) =>
    assistantMessage({
      id,
      parts: { version: 1, parts: [{ type: "text", text }] },
      ...over,
    })
  /** Leaves matching requests unanswered, so their mutation stays pending. */
  const hangRequests = (match: (r: Request) => boolean) => {
    const real = globalThis.fetch
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, init) : input
      return match(request) ? new Promise<Response>(() => {}) : real(input, init)
    })
  }
  const thread = (last: Partial<TestMessage> = {}) => [
    userMessage("First question", { id: "u1" }),
    reply("a1", "First answer"),
    userMessage("Second question", { id: "u2" }),
    reply("a2", "Second answer", last),
  ]

  it("offers Regenerate only on the last completed reply", async () => {
    setup({ messages: thread() })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    expect(screen.getAllByRole("button", { name: "Regenerate" })).toHaveLength(1)
  })

  it("regenerates the last reply and arms its stream", async () => {
    http.route(REGENERATE, { message_id: "a3" })
    setup({ messages: thread() })

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "POST" && r.path === REGENERATE)).toBe(true))
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    expect(ScriptedEventSource.instances[0].url).toContain("message=a3")
    expect(http.requests.some(isSend)).toBe(false)
  })

  it("hides Regenerate and arrows once its own stream is armed on the last persisted reply", async () => {
    http.route(REGENERATE, { message_id: "a3" })
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })

    const button = await screen.findByRole("button", { name: "Regenerate" })
    // The refetch after the POST sees the server's view: a2 is inactive now.
    http.route(MESSAGES_PATH, thread().slice(0, 3), 200)
    await userEvent.click(button)
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))

    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
    expect(screen.queryByText("Second answer")).toBeNull()
  })

  it("hides Regenerate, disables the arrows and locks the composer while a regenerate is in flight", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await screen.findByRole("button", { name: "Regenerate" })
    hangRequests((r) => r.method === "POST" && r.url.endsWith("/regenerate"))

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }))

    await waitFor(() => expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull())
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
    expect(screen.getByPlaceholderText("Ask about your networks…")).toBeDisabled()
  })

  it("hides Regenerate and disables the arrows while a send is in flight", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await screen.findByRole("button", { name: "Regenerate" })
    hangRequests((r) => r.method === "POST" && new URL(r.url).pathname === MESSAGES_PATH)
    await userEvent.type(screen.getByPlaceholderText("Ask about your networks…"), "Hi{Enter}")

    await waitFor(() => expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull())
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
  })

  it("keeps the arrows mounted but disabled while a version switch is pending", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    hangRequests((r) => r.method === "PUT" && r.url.endsWith("/active-version"))
    await userEvent.click(await screen.findByRole("button", { name: "Previous version" }))

    await waitFor(() => expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled())
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled()
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
  })

  it("steps to the previous version with a PUT and shows the refreshed reply", async () => {
    http.route(ACTIVE, null, 204)
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })

    expect(await screen.findByText("2/2")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled()
    http.route(MESSAGES_PATH, [
      ...thread().slice(0, 3),
      reply("a2b", "Older answer", { version_index: 1, version_count: 2 }),
    ], 200)
    await userEvent.click(screen.getByRole("button", { name: "Previous version" }))

    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "PUT" && r.path === ACTIVE)?.body).toEqual({ index: 1 }),
    )
    expect(await screen.findByText("Older answer")).toBeTruthy()
    expect(screen.getByText("1/2")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
  })

  it("shows no arrows on a frozen reply", async () => {
    setup({
      messages: [...thread(), userMessage("Third question", { id: "u3" })],
    })

    expect(await screen.findByText("Third question")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
  })

  it("hides Regenerate and arrows while a turn streams", async () => {
    setup({
      messages: [
        ...thread({ version_index: 2, version_count: 2 }),
        userMessage("Third", { id: "u3" }),
        streamingMessage,
      ],
    })

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
  })
})

/**
 * If a turn is orphaned server-side (process restart mid-turn), the messages
 * endpoint can keep answering with a message stuck at status "streaming" even
 * after the client has run that id's stream to a terminal state. Without the
 * finishedRef guard, the resume effect re-arms the same id on every refetch,
 * opening a fresh EventSource each time. Cancelling is terminal too.
 */
describe("ChatPane stream teardown", () => {
  it("arms a stuck streaming message at most once", async () => {
    setup({ messages: [streamingMessage] })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))

    // The turn ends, but the refetch behind the handover still answers
    // "streaming", so the resume effect sees a live candidate all over again.
    act(() => ScriptedEventSource.instances[0].emit({ event: "done", outcome: "complete" }))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })

    expect(ScriptedEventSource.instances.length).toBe(1)
    // One GET on mount and one for the handover. A third means the terminal
    // effect fired again after it had already cleared the live id.
    expect(messageGets()).toBe(2)
  })

  it("refreshes every open report when a tool result touches reports", async () => {
    ScriptedEventSource.script = [
      { event: "part", index: 0, part: { type: "report-ref", report_id: "r9", name: "Project report" } },
      { event: "tool-result", id: "t1", summary: "saved", touched: ["reports"] },
      { event: "done", outcome: "complete" },
    ]
    const { client } = setup({ messages: [streamingMessage] })

    const invalidated = recordInvalidations(client)
    await waitFor(() => {
      expect(invalidated.some((k) => k.length === 1 && k[0] === "report")).toBe(true)
    })
  })

  it("refreshes the network's board the moment a chart-ref part lands", async () => {
    ScriptedEventSource.script = [
      {
        event: "part",
        index: 0,
        part: {
          type: "chart-ref",
          project_id: "p1",
          scope_kind: "network",
          scope_id: "results/networks/base.record",
          entry_id: "e1",
          title: "Energy balance",
          gist: "Wind carries the winter.",
        },
      },
      { event: "done", outcome: "complete" },
    ]
    const { client } = setup({ messages: [streamingMessage] })

    const invalidated = recordInvalidations(client)
    await waitFor(() => {
      expect(invalidated.some((k) => k[0] === "boards" && k[2] === "board")).toBe(true)
    })
  })

  it("keeps the stream's own error text on the message it hands over to", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))

    // The server stores that the turn failed but not why, so only the client
    // still holds the named reason.
    http.route(MESSAGES_PATH, [userMessage("hi"), assistantMessage({ id: "m2", status: "error" })], 200)
    act(() => {
      ScriptedEventSource.instances[0].emit({ event: "failure", kind: "timeout", message: "Turn timed out" })
      ScriptedEventSource.instances[0].emit({ event: "done", outcome: "error" })
    })

    expect(await screen.findByRole("button", { name: /retry/i })).toBeTruthy()
    expect(screen.getByText("Turn timed out")).toBeTruthy()
    expect(screen.queryByText(/something went wrong/i)).toBeNull()
  })

  it("shows the stream's error when the handover refetch still reads the row as streaming", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))

    // The server emits the error event before it commits the row's terminal
    // status, so the refetch the handover triggers can still answer "streaming".
    http.route(MESSAGES_PATH, [userMessage("hi"), assistantMessage({ id: "m2", status: "streaming" })], 200)
    act(() => {
      ScriptedEventSource.instances[0].emit({
        event: "failure",
        kind: "provider",
        message: "status_code: 400, refused",
        status: 400,
      })
      ScriptedEventSource.instances[0].emit({ event: "done", outcome: "error" })
    })
    await waitFor(() => expect(messageGets()).toBeGreaterThanOrEqual(2))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })

    expect(screen.getByText("status_code: 400, refused")).toBeTruthy()
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
  })

  describe("a provider refusal of the model settings", () => {
    const REFUSAL = "status_code: 400, model_name: gpt-x, body: {'error': 'no such model'}"

    const failTurn = async (permissions?: string[]) => {
      setup({ messages: [userMessage("hi"), streamingMessage], permissions })
      await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
      http.route(MESSAGES_PATH, [userMessage("hi"), assistantMessage({ id: "m2", status: "error" })], 200)
      act(() => {
        ScriptedEventSource.instances[0].emit({ event: "failure", kind: "provider", message: REFUSAL, status: 400 })
        ScriptedEventSource.instances[0].emit({ event: "done", outcome: "error" })
      })
      await screen.findByText(REFUSAL)
    }

    it("shows the provider's message with no Retry and links an admin to the model settings", async () => {
      await failTurn(["system:manage"])

      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      const link = await screen.findByRole("link", { name: "Check model settings" })
      expect(link).toHaveAttribute("href", "/admin/models")
      expect(link.className).toContain("border")
      expect(link.className).not.toContain("underline")
    })

    it("does not link a user who holds only users:manage", async () => {
      await failTurn(["users:manage"])

      expect(screen.getByText("Ask an admin to check the assistant's model settings")).toBeTruthy()
      expect(screen.queryByRole("link", { name: "Check model settings" })).toBeNull()
    })

    it("tells anyone else to ask an admin, with no link", async () => {
      await failTurn()

      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      expect(screen.getByText("Ask an admin to check the assistant's model settings")).toBeTruthy()
      expect(screen.queryByRole("link", { name: "Check model settings" })).toBeNull()
    })

    it("keeps no Retry once the persisted message replaces the live one", async () => {
      await failTurn()
      await waitFor(() => expect(messageGets()).toBeGreaterThanOrEqual(2))
      await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull())

      expect(screen.getByText(REFUSAL)).toBeTruthy()
      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
    })
  })

  it("keeps Retry and the generic text for a provider 5xx", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    http.route(MESSAGES_PATH, [userMessage("hi"), assistantMessage({ id: "m2", status: "error" })], 200)
    act(() => {
      ScriptedEventSource.instances[0].emit({
        event: "failure",
        kind: "provider",
        message: "The model provider is unavailable.",
        status: 503,
      })
      ScriptedEventSource.instances[0].emit({ event: "done", outcome: "error" })
    })

    expect(await screen.findByRole("button", { name: /retry/i })).toBeTruthy()
    expect(screen.getByText("The model provider is unavailable.")).toBeTruthy()
    expect(screen.queryByText(/model settings/i)).toBeNull()
  })

  describe("with no working model", () => {
    it("disables the composer and says so, linking an admin to the model settings", async () => {
      setup({ agent: "unconfigured", permissions: ["system:manage"] })

      const box = await screen.findByPlaceholderText("No working model yet")
      expect(box).toBeDisabled()
      const link = await screen.findByRole("link", { name: "Manage models" })
      expect(link).toHaveAttribute("href", "/admin/models")
    })

    it("tells a non-admin to ask an admin", async () => {
      setup({ agent: "unconfigured" })

      expect(await screen.findByPlaceholderText("No working model yet")).toBeDisabled()
      expect(screen.getByText("Ask an admin to enable a model")).toBeTruthy()
      expect(screen.queryByRole("link", { name: "Manage models" })).toBeNull()
    })
  })

  it("hands a cancelled turn over to its persisted message", async () => {
    ScriptedEventSource.script = [{ event: "text-delta", delta: "Partial" }]
    setup({ messages: [streamingMessage] })

    await screen.findByRole("button", { name: "Stop" })
    const before = http.requests.length
    http.route(
      MESSAGES_PATH,
      [
        assistantMessage({
          id: "m2",
          status: "cancelled",
          parts: { version: 1, parts: [{ type: "text", text: "Partial, saved" }] },
        }),
      ],
      200,
    )
    act(() => ScriptedEventSource.instances[0].emit({ event: "done", outcome: "cancelled" }))

    expect(await screen.findByText("Partial, saved")).toBeTruthy()
    expect(screen.getByText("Stopped")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()
    expect(http.requests.length).toBeGreaterThan(before)
    expect(ScriptedEventSource.instances.length).toBe(1)
  })
})

describe("ChatPane remount mid-turn", () => {
  it("re-attaches to the turn in flight after a remount while the session detail is still fresh", async () => {
    // A workspace layout flip (the first editor tab opening, the chat panel
    // toggled) remounts the pane while a turn streams. The live id lived only
    // in the unmounted pane's state, and the cached session detail - fresh
    // under its 5s staleTime, fetched before the turn started - still says
    // live_message_id null, so the remounted pane can only rediscover the
    // turn through the streaming row in the messages cache.
    http.route("/api/v1/version/", { ...VERSION, agent: "ready" as const, agent_models: [] })
    http.route("/api/v1/auth/me", ME)
    http.route(SESSION_PATH, session({ live_message_id: null }), 200)
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    http.route(MESSAGES_PATH, [], 200)

    const client = testQueryClient()
    const Wrapper = wrapper(client)
    const pane = (key: string) => (
      <Wrapper>
        <AuthProvider>
          <ChatPane key={key} sessionId="s1" projectId="p1" />
        </AuthProvider>
      </Wrapper>
    )
    const view = render(pane("before-remount"))

    const box = await screen.findByPlaceholderText(/ask/i)
    // Let the auth probe settle so it does not consume the reply queued below.
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    http.reply({ message_id: "m9" })
    // The send's invalidation refetch finds the half-written turn, the row the
    // remounted pane has to fall back to.
    http.route(
      MESSAGES_PATH,
      [userMessage("hi"), assistantMessage({ id: "m9", status: "streaming" })],
      200,
    )
    await userEvent.type(box, "hi{enter}")

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    expect(ScriptedEventSource.instances[0].url).toContain("message=m9")
    await waitFor(() => expect(messageGets()).toBeGreaterThanOrEqual(2))

    view.rerender(pane("after-remount"))

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(2))
    expect(ScriptedEventSource.instances[1].url).toContain("message=m9")
  })
})

describe("ChatPane turn controls", () => {
  const answered = assistantMessage({
    created_at: "2026-08-17T12:00:00Z",
    parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
  })

  it("footnotes the tokens a turn cost in a tooltip", async () => {
    setup({
      messages: [{ ...answered, input_tokens: 1200, output_tokens: 340 }],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out)")).toBeTruthy()
  })

  it("adds the cached count to the token tooltip when tokens were reused", async () => {
    setup({
      messages: [
        { ...answered, input_tokens: 1200, output_tokens: 340, cache_read_tokens: 900 },
      ],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out / 900 cached)")).toBeTruthy()
  })

  it("leaves the cached count out of the tooltip when nothing was cached", async () => {
    setup({
      messages: [{ ...answered, input_tokens: 1200, output_tokens: 340, cache_read_tokens: 0 }],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out)")).toBeTruthy()
  })

  it("leaves out the token trigger when the turn has no usage recorded", async () => {
    setup({
      messages: [{ ...answered, input_tokens: null, output_tokens: null }],
    })
    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Token usage" })).toBeNull()
  })

  it("shows when the turn landed and copies its text", async () => {
    const { writeText, restore } = stubClipboard()
    restoreClipboard = restore
    setup({ messages: [answered] })

    expect(await screen.findByText(/17 Aug/)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith("Two networks.")
  })

  it("drops the footer from a stopped turn that only ran tools", async () => {
    ScriptedEventSource.script = [{ event: "part", index: 0, part: toolCall("t1", "write_report") }]
    // Holding the handover back keeps the live turn on screen, which is the only
    // state with no text, no usage and no timestamp to footnote.
    holdBack(MESSAGES_PATH, 300)
    setup({ messages: [streamingMessage] })

    await screen.findByRole("button", { name: "Stop" })
    act(() => ScriptedEventSource.instances[0].emit({ event: "done", outcome: "cancelled" }))

    expect(await screen.findByText("Stopped")).toBeTruthy()
    expect(document.querySelector('[data-slot="ai-turn-actions"]')).toBeNull()
  })

  it("copies what a stopped turn managed to write", async () => {
    const { writeText, restore } = stubClipboard()
    restoreClipboard = restore
    setup({
      messages: [
        assistantMessage({
          status: "cancelled",
          parts: { version: 1, parts: [{ type: "text", text: "Half an answer" }] },
        }),
      ],
    })

    expect(await screen.findByText("Half an answer")).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith("Half an answer")
  })
})

describe("ChatPane tool state", () => {
  const emptyToolTurn = (status: TestMessage["status"]) =>
    assistantMessage({
      status,
      parts: {
        version: 1,
        parts: [{ type: "tool-call", id: "t1", name: "write_report", args: {}, summary: "" }],
      },
    })

  const entryState = () =>
    document
      .querySelector(`[data-slot="ai-tool-entry"] [data-state]`)
      ?.getAttribute("data-state")

  /** The entries only exist once the group is open. */
  const openGroup = async () => {
    await userEvent.click(await screen.findByText("Tools used (1)"))
    expect(await screen.findByText("write_report")).toBeTruthy()
  }

  it("counts a summary-less call as done once the turn has completed", async () => {
    setup({ messages: [emptyToolTurn("complete")] })
    await openGroup()

    expect(entryState()).toBe("done")
  })

  it("leaves a summary-less call incomplete when the turn was stopped", async () => {
    setup({ messages: [emptyToolTurn("cancelled")] })
    await openGroup()

    expect(entryState()).toBe("incomplete")
  })
})

describe("ChatPane composer", () => {
  const failed = [userMessage("Compare my networks"), assistantMessage({ status: "error" })]

  it("renders the attach and dictate affordances in the toolbar", async () => {
    setup({ messages: [] })

    expect(await screen.findByRole("button", { name: "Attach" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "Dictate" })).toBeTruthy()
  })

  it("clears on a send that lands and keeps the text on one that does not", async () => {
    setup({ messages: [] })
    const box = await screen.findByPlaceholderText(/ask/i)

    // The auth probe fetches once version has loaded. Let it settle so it does
    // not consume the 409 queued for the send below.
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(http.requests.filter(isSend).length).toBe(1))
    expect(box).toHaveValue("First question")

    http.reply({ message_id: "m9" })
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(box).toHaveValue(""))
  })

  it("refocuses the composer after the send's disabled blip", async () => {
    setup({ messages: [] })
    const box = await screen.findByPlaceholderText(/ask/i)

    // Let the auth probe settle so it does not consume the reply queued below.
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    http.reply({ message_id: "m9" })
    holdBack(MESSAGES_PATH, 150, "POST")
    await userEvent.type(box, "First question{enter}")
    await waitFor(() => expect(box).toBeDisabled())

    // The browser drops focus from a disabled element. jsdom neither does that
    // nor lets a disabled element blur, so park focus on the body by hand.
    document.body.tabIndex = -1
    document.body.focus()
    document.body.removeAttribute("tabindex")

    await waitFor(() => expect(box).toHaveValue(""))
    await waitFor(() => expect(box).toHaveFocus())
  })

  it("leaves focus alone when the user moved it during a send", async () => {
    setup({ messages: [] })
    const box = await screen.findByPlaceholderText(/ask/i)

    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    http.reply({ message_id: "m9" })
    holdBack(MESSAGES_PATH, 150, "POST")
    await userEvent.type(box, "First question{enter}")
    await waitFor(() => expect(box).toBeDisabled())

    const elsewhere = screen.getByRole("button", { name: "Attach" })
    elsewhere.focus()

    await waitFor(() => expect(box).toHaveValue(""))
    await waitFor(() => expect(box).toBeEnabled())
    expect(elsewhere).toHaveFocus()
  })

  it("leaves a draft alone when a failed turn is retried", async () => {
    http.route(`${MESSAGES_PATH}/m2/regenerate`, { message_id: "m3" })
    setup({ messages: failed })
    const box = await screen.findByPlaceholderText(/ask/i)

    await userEvent.type(box, "A different thought")
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.path === `${MESSAGES_PATH}/m2/regenerate`)).toBe(true),
    )
    expect(box).toHaveValue("A different thought")
  })
})

describe("ChatPane empty session", () => {
  it("shows just the composer and log, no hero heading or footer, at both widths", async () => {
    setup({ messages: [] })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByText(/where would you like to start/i)).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })

  it("carries no hero heading or footer in the wide pane either", async () => {
    setup({ messages: [], fill: true })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByText(/where would you like to start/i)).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})

describe("ChatPane autofocus", () => {
  it("focuses the composer on mount when filling", async () => {
    setup({ messages: [], fill: true })

    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(box).toHaveFocus())
  })

  it("leaves the composer unfocused in the side pane", async () => {
    setup({ messages: [] })

    expect(await screen.findByPlaceholderText(/ask/i)).not.toHaveFocus()
  })
})

describe("ChatPane conversation", () => {
  it("renders the log with a docked composer for a session with turns, no hero", async () => {
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
        }),
      ],
      fill: true,
    })

    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})

describe("ChatPane draft stash", () => {
  // The stash is module-level, so each test owns its session ids.
  const mount = (prefix: string) => {
    for (const id of [`${prefix}-a`, `${prefix}-b`]) {
      http.route(`/api/v1/agent/sessions/${id}`, session({ id }), 200)
      http.route(`/api/v1/agent/sessions/${id}/messages`, [], 200)
    }
    http.route("/api/v1/version/", VERSION)
    http.route("/api/v1/auth/me", ME)
    const Wrapper = wrapper(testQueryClient())
    const ui = (id: string) => (
      <Wrapper>
        <AuthProvider>
          <ChatPane key={id} sessionId={id} projectId="p1" />
        </AuthProvider>
      </Wrapper>
    )
    const view = render(ui(`${prefix}-a`))
    return { view, ui, a: `${prefix}-a`, b: `${prefix}-b` }
  }

  it("restores the draft after switching to another session and back", async () => {
    const { view, ui, a, b } = mount("draft-switch")
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "Half a thought")

    view.rerender(ui(b))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("")

    view.rerender(ui(a))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Half a thought")
  })

  it("clears the draft on a send that lands", async () => {
    const { view, ui, a } = mount("draft-sent")
    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    http.reply({ message_id: "m9" })
    await userEvent.type(box, "Sent text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(box).toHaveValue(""))

    view.unmount()
    render(ui(a))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("")
  })

  it("clears the draft when the pane unmounts before the send lands", async () => {
    const { view, ui, a } = mount("draft-midflight")
    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    http.reply({ message_id: "m9" })
    await userEvent.type(box, "In flight")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    view.unmount()
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path.endsWith(`${a}/messages`)),
      ).toBe(true),
    )

    render(ui(a))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("")
  })

  it("keeps the draft across a remount when the send is rejected", async () => {
    const { view, ui, a } = mount("draft-rejected")
    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.type(box, "Not sent")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path.endsWith(`${a}/messages`)),
      ).toBe(true),
    )

    view.unmount()
    render(ui(a))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Not sent")
  })

  it("keeps the typed text in the draft when its send is rejected", async () => {
    const { view, ui, a } = mount("draft-rejected-send")
    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.type(box, "plan it")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path.endsWith(`${a}/messages`)),
      ).toBe(true),
    )

    view.unmount()
    render(ui(a))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("plan it")
  })
})

describe("ChatPane composer focus", () => {
  it("focuses the composer when fill flips on for an already-mounted pane", async () => {
    const { view, Wrapper } = setup({ fill: false })
    const box = await screen.findByPlaceholderText(/ask/i)
    expect(document.activeElement).not.toBe(box)
    view.rerender(
      <Wrapper>
        <AuthProvider>
          <ChatPane sessionId="s1" projectId="p1" fill />
        </AuthProvider>
      </Wrapper>,
    )
    await waitFor(() => expect(document.activeElement).toBe(box))
  })
})

describe("ChatPane initial message", () => {
  it("sends the handed-in message once on mount and reports it sent", async () => {
    const onInitialSent = vi.fn()
    setup({ messages: [], initialMessage: { content: "Kick this off" }, onInitialSent })

    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.find(isSend)?.body).toEqual({ content: "Kick this off" })
    expect(onInitialSent).toHaveBeenCalledTimes(1)

    // Typing re-renders the pane, so the ref guard must keep it from firing again.
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "more")
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(http.requests.filter(isSend)).toHaveLength(1)
    expect(onInitialSent).toHaveBeenCalledTimes(1)
  })

  it("leaves the composer text alone when handing off the initial message", async () => {
    setup({ messages: [], initialMessage: { content: "Kick this off" } })

    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(box).toHaveValue("")
  })

  it("sends nothing on mount without an initial message", async () => {
    setup({ messages: [] })

    await screen.findByPlaceholderText(/ask/i)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(http.requests.some(isSend)).toBe(false)
  })
})

describe("ChatPane queued message", () => {
  const PROJECT_ID = "11111111-1111-1111-1111-111111111111"

  it("sends a queued message as a turn, reports it, and opens no tab", async () => {
    useTabStore.setState({
      activeProjectId: PROJECT_ID,
      projects: { [PROJECT_ID]: { groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" } },
    })
    const onQueuedSent = vi.fn()
    const queued = { content: 'Adjust the figure "Energy balance"' }
    setup({ projectId: PROJECT_ID, messages: [], queuedMessage: queued, onQueuedSent })

    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.find(isSend)?.body).toEqual(queued)
    expect(onQueuedSent).toHaveBeenCalledTimes(1)
    expect(useTabStore.getState().projects[PROJECT_ID].groups[0].entries).toEqual([])

    // A re-render with the same object sends nothing more.
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "more")
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(http.requests.filter(isSend)).toHaveLength(1)
  })
})

describe("ChatPane model selector", () => {
  /** The composer box; the model picker now lives inside its toolbar. */
  const composer = () => document.querySelector('[data-slot="ai-prompt-input"]')

  it("shows a single configured model as a plain label in the composer", async () => {
    setup({ agentModels: ["claude-sonnet-4-5"] })

    const label = await screen.findByText("claude-sonnet-4-5")
    expect(composer()?.contains(label)).toBe(true)
    expect(screen.queryByRole("button", { name: "claude-sonnet-4-5" })).toBeNull()

    await userEvent.click(label)
    expect(screen.queryAllByRole("option")).toHaveLength(0)
  })

  it("patches the session's model when one of several is picked", async () => {
    setup({ agentModels: ["model-a", "model-b"] })

    const trigger = await screen.findByRole("button", { name: "model-a" })
    expect(composer()?.contains(trigger)).toBe(true)

    await userEvent.click(trigger)
    await userEvent.click(await screen.findByRole("option", { name: /model-b/ }))

    await waitFor(() => {
      const patch = http.requests.find(
        (r) => r.method === "PATCH" && r.path === "/api/v1/agent/sessions/s1",
      )
      expect(patch?.body).toEqual({ model: "model-b" })
    })
  })

  it("renders no model bar above the conversation", async () => {
    setup({ agentModels: ["model-a", "model-b"] })

    const trigger = await screen.findByRole("button", { name: "model-a" })
    const log = screen.getByRole("log")
    // The conversation comes first, the selector sits below it with the composer.
    expect(log.compareDocumentPosition(trigger) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it("shows the Manage models… footer for an admin", async () => {
    setup({ agentModels: ["model-a", "model-b"], permissions: ["system:manage"] })

    await userEvent.click(await screen.findByRole("button", { name: "model-a" }))
    expect(await screen.findByRole("link", { name: "Manage models…" })).toHaveAttribute(
      "href",
      "/admin/models",
    )
  })

  it("hides the Manage models… footer for a member", async () => {
    setup({ agentModels: ["model-a", "model-b"] })

    await userEvent.click(await screen.findByRole("button", { name: "model-a" }))
    await screen.findByRole("option", { name: /model-b/ })
    expect(screen.queryByRole("link", { name: "Manage models…" })).not.toBeInTheDocument()
  })
})

type Monitor = components["schemas"]["MonitorResponse"]

const runMonitor = (over: Partial<Monitor> = {}): Monitor => ({
  id: "mon-1",
  kind: "run",
  subject_id: "run-1",
  name: "cfg.yaml",
  state: "armed",
  started_at: "2026-08-17T09:00:00Z",
  run_status: "RUNNING",
  ...over,
})

const taskMonitor = (over: Partial<Monitor> = {}): Monitor => ({
  id: "mon-2",
  kind: "task",
  subject_id: "task-1",
  name: "Import network",
  state: "armed",
  started_at: "2026-08-17T09:00:00Z",
  run_status: null,
  ...over,
})

describe("ChatPane waiting on monitors", () => {
  const withRunMonitor = {
    sessions: [session({ monitors: [runMonitor()] })],
    runs: [{ ...RUN, id: "run-1", status: "RUNNING" as const, configfile: "cfg.yaml" }],
  }

  const withRunAndTask = {
    sessions: [session({ monitors: [runMonitor(), taskMonitor()] })],
    runs: [{ ...RUN, id: "run-1", status: "RUNNING" as const, configfile: "cfg.yaml" }],
  }

  it("renders no card without monitors", async () => {
    setup({ sessions: [session({ monitors: [] })] })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByText(/waiting on/i)).toBeNull()
    expect(screen.queryByText("cfg.yaml")).toBeNull()
  })

  it("renders a single monitor as one header-less row", async () => {
    setup(withRunMonitor)

    await screen.findByText("cfg.yaml")
    expect(screen.queryByRole("button", { name: /waiting on/i })).toBeNull()
    expect(screen.queryByText(/waiting on/i)).toBeNull()
  })

  it("keeps the card visible while a turn streams", async () => {
    ScriptedEventSource.script = [{ event: "text-delta", delta: "Looking" }]
    setup({
      messages: [userMessage("hi"), streamingMessage],
      sessions: [session({ monitors: [runMonitor()], live_message_id: "m2" })],
      runs: [{ ...RUN, id: "run-1", status: "RUNNING" as const, configfile: "cfg.yaml" }],
    })

    await screen.findByRole("button", { name: "Stop" })
    expect(screen.getByText("cfg.yaml")).toBeInTheDocument()
  })

  it("counts monitors by kind in the header above one row each", async () => {
    setup({
      sessions: [
        session({
          monitors: [runMonitor(), runMonitor({ id: "mon-3", subject_id: "run-2", name: "cfg2.yaml" }), taskMonitor()],
        }),
      ],
      runs: [{ ...RUN, id: "run-1", status: "RUNNING" as const, configfile: "cfg.yaml" }],
    })

    expect(await screen.findByText("Waiting on 2 runs and 1 task")).toBeInTheDocument()
    expect(screen.getByText("cfg.yaml")).toBeInTheDocument()
    expect(screen.getByText("cfg2.yaml")).toBeInTheDocument()
    expect(screen.getByText("Import network")).toBeInTheDocument()
  })

  it("links a run row to its run tab and shows the runs view's badge", async () => {
    setup(withRunMonitor)

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", "/projects/p1/runs/run-1")
    expect(screen.getByText("Running")).toBeInTheDocument()
  })

  it("renders a task row inert, with no link and no badge", async () => {
    setup(withRunAndTask)

    const task = await screen.findByText("Import network")
    expect(task.closest("a")).toBeNull()
    // Only the run row is a link; the task carries no status badge.
    expect(screen.getAllByRole("link")).toHaveLength(1)
  })

  it("remembers the collapsed toggle across a remount, opening expanded on a fresh key", async () => {
    const first = setup(withRunAndTask)
    const header = await screen.findByRole("button", { name: /waiting on/i })
    // No stored value on the first arm, so the card opens expanded.
    expect(header).toHaveAttribute("aria-expanded", "true")
    expect(screen.getByText("Import network")).toBeInTheDocument()

    await userEvent.click(header)
    expect(header).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("Import network")).toBeNull()

    first.view.unmount()
    setup(withRunAndTask)
    const restored = await screen.findByRole("button", { name: /waiting on/i })
    expect(restored).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("Import network")).toBeNull()
  })

  it("shows a fired run monitor's real status on the pending card", async () => {
    setup({
      sessions: [session({ monitors: [runMonitor({ state: "fired", settled_at: "2026-08-17T09:05:00Z" })] })],
      runs: [{ ...RUN, id: "run-1", status: "COMPLETED", configfile: "cfg.yaml" }],
    })

    expect(await screen.findByText("Completed")).toBeInTheDocument()
  })

  it("shows a fired task monitor as done on the pending card", async () => {
    setup({
      sessions: [session({ monitors: [taskMonitor({ state: "fired", settled_at: "2026-08-17T09:05:00Z" })] })],
    })

    expect(await screen.findByText("Done")).toBeInTheDocument()
  })

  it(
    "polls the session detail until a resume turn's live_message_id appears, with no prior runs seen, then attaches",
    async () => {
      // The regression this guards: a run dispatched mid-turn used to be missed
      // when its own run never showed up in the polled runs list at all. Now
      // settling is discovered purely off this session's own detail, with the
      // runs list left empty throughout.
      setup({ sessions: [session({ monitors: [runMonitor()] })], runs: [] })
      await screen.findByText("cfg.yaml")

      http.route(SESSION_PATH, session({ monitors: [], live_message_id: "resume-1" }), 200)

      await waitFor(
        () =>
          expect(
            ScriptedEventSource.instances.some((s) => s.url.includes("message=resume-1")),
          ).toBe(true),
        { timeout: 4000 },
      )
    },
  )

  it(
    "arms live off a mid-turn snakemake dispatch, showing the card while still streaming without polling, then hands off to the resume turn once the turn ends",
    async () => {
      // A run dispatched mid-turn arms live off the tool-result's `touched` resources, with no poll since the turn's live_message_id already covers it.
      setup({
        sessions: [session({ live_message_id: "m-live" })],
        runs: [],
      })
      await waitFor(() =>
        expect(ScriptedEventSource.instances.some((s) => s.url.includes("message=m-live"))).toBe(true),
      )
      const live = ScriptedEventSource.instances.find((s) => s.url.includes("message=m-live"))!

      const sessionGets = () =>
        http.requests.filter((r) => r.method === "GET" && r.path === SESSION_PATH).length
      const beforeDispatch = sessionGets()

      // The dispatch arms the monitor server-side while the turn is still live.
      http.route(SESSION_PATH, session({ monitors: [runMonitor()], live_message_id: "m-live" }), 200)
      act(() => {
        live.emit({ event: "part", index: 0, part: toolCall("t1", "snakemake") })
        live.emit({ event: "tool-result", id: "t1", summary: "dispatched", touched: ["runs", "session"] })
      })

      // The `session` in `touched` is what refetches the session mid-turn, beyond the mount fetch.
      await waitFor(() => expect(sessionGets()).toBeGreaterThan(beforeDispatch))
      const afterDispatch = sessionGets()

      // The card shows as soon as the refetch carries the armed monitor,
      // mid-turn, and no poll of its own fires on top of that one-shot
      // refetch while the turn is still live.
      await screen.findByText("cfg.yaml")
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 300))
      })
      expect(sessionGets()).toBe(afterDispatch)

      // The turn ends; the server has since cleared its own live_message_id.
      http.route(SESSION_PATH, session({ monitors: [runMonitor()], live_message_id: null }), 200)
      act(() => {
        live.emit({ event: "done", outcome: "complete" })
      })

      // The card stays put, and the now-idle session starts polling again.
      expect(screen.getByText("cfg.yaml")).toBeInTheDocument()

      http.route(SESSION_PATH, session({ monitors: [], live_message_id: "resume-2" }), 200)
      await waitFor(
        () =>
          expect(
            ScriptedEventSource.instances.some((s) => s.url.includes("message=resume-2")),
          ).toBe(true),
        { timeout: 4000 },
      )
    },
  )

  it(
    "refetches messages when a pending monitor drops with no live id ever attaching, so a fast resume reply still surfaces",
    async () => {
      // The regression this guards: a resume turn that both starts and
      // finishes inside one poll gap never shows a live_message_id at all -
      // the monitor is just gone on the next poll. Without a refetch here the
      // reply would stay hidden until a reload or a window-focus refetch.
      setup({
        sessions: [session({ monitors: [runMonitor()] })],
        runs: [{ ...RUN, id: "run-1", status: "RUNNING" as const, configfile: "cfg.yaml" }],
      })
      await screen.findByText("cfg.yaml")

      const before = messageGets()
      http.route(SESSION_PATH, session({ monitors: [], live_message_id: null }), 200)
      http.route(
        MESSAGES_PATH,
        [assistantMessage({ id: "resume-reply", parts: { version: 1, parts: [{ type: "text", text: "All set." }] } })],
        200,
      )

      await waitFor(() => expect(messageGets()).toBeGreaterThan(before), { timeout: 4000 })
      expect(await screen.findByText("All set.")).toBeInTheDocument()
    },
  )

  it(
    "suppresses the drop-detection refetch when the same poll also carries a live_message_id",
    async () => {
      // The turn's own stream already covers the messages handover once it
      // ends (attaching through the freshly-arrived live_message_id), so the
      // drop-detection safety net firing on top of that would just be a
      // second, wasted messages GET.
      setup({
        sessions: [session({ monitors: [runMonitor()] })],
        runs: [{ ...RUN, id: "run-1", status: "RUNNING" as const, configfile: "cfg.yaml" }],
      })
      await screen.findByText("cfg.yaml")

      const before = messageGets()
      http.route(SESSION_PATH, session({ monitors: [], live_message_id: "resume-1" }), 200)

      await waitFor(
        () =>
          expect(
            ScriptedEventSource.instances.some((s) => s.url.includes("message=resume-1")),
          ).toBe(true),
        { timeout: 4000 },
      )
      expect(messageGets()).toBe(before)
    },
  )

  it(
    "does not refetch messages again on a later poll once a dropped monitor id has already been consumed",
    async () => {
      vi.useFakeTimers()
      setup({
        sessions: [session({ monitors: [runMonitor(), taskMonitor()] })],
        runs: [{ ...RUN, id: "run-1", status: "RUNNING" as const, configfile: "cfg.yaml" }],
      })
      // Let the mount fetch (and its effects) settle before counting requests.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
      const before = messageGets()

      // The run monitor drops; the task monitor stays armed, so the session
      // keeps polling afterward instead of going idle.
      http.route(SESSION_PATH, session({ monitors: [taskMonitor()] }), 200)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2200)
      })
      expect(messageGets()).toBeGreaterThan(before)
      const afterFirstDrop = messageGets()

      // The next several polls see the same, unchanged monitor set - no new
      // drop, so prevMonitorIdsRef must keep the safety net from firing again.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(6000)
      })
      expect(messageGets()).toBe(afterFirstDrop)

      vi.useRealTimers()
    },
  )

  it("picks up a task monitor's settle through the same session poll", async () => {
    setup({ sessions: [session({ monitors: [taskMonitor()] })] })
    await screen.findByText("Import network")

    http.route(SESSION_PATH, session({ monitors: [], live_message_id: "resume-2" }), 200)

    await waitFor(
      () =>
        expect(ScriptedEventSource.instances.some((s) => s.url.includes("message=resume-2"))).toBe(
          true,
        ),
      { timeout: 4000 },
    )
  })

  it("polls nothing when a session carries no monitors and nothing is streaming", async () => {
    setup({ sessions: [session({ monitors: [] })] })
    await screen.findByPlaceholderText(/ask/i)

    const before = http.requests.filter((r) => r.path === SESSION_PATH).length
    await new Promise((resolve) => setTimeout(resolve, 2500))
    expect(http.requests.filter((r) => r.path === SESSION_PATH).length).toBe(before)
  })

  it("attaches on load through the session's live_message_id alone, with no message scan", async () => {
    // No streaming message in the fixture at all - if this attached, it can
    // only be reading the session's own field.
    setup({ sessions: [session({ live_message_id: "m2" })], messages: [] })

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    expect(ScriptedEventSource.instances[0].url).toContain("message=m2")
  })

  it("backs the session poll off from 2s to 10s once a pending monitor has sat over a minute", async () => {
    vi.useFakeTimers()
    const pending = runMonitor({ state: "fired", settled_at: "2020-01-01T00:00:00Z" })
    setup({
      sessions: [session({ monitors: [pending] })],
      runs: [{ ...RUN, id: "run-1", status: "COMPLETED", configfile: "cfg.yaml" }],
    })
    // Let the mount fetch (and its effects) settle before counting requests.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    const before = http.requests.filter((r) => r.path === SESSION_PATH).length

    // Nothing yet at the point a 2s cadence would have already polled again.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000)
    })
    expect(http.requests.filter((r) => r.path === SESSION_PATH).length).toBe(before)

    // Exactly one more poll once the 10s mark is crossed.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000)
    })
    expect(http.requests.filter((r) => r.path === SESSION_PATH).length).toBe(before + 1)

    vi.useRealTimers()
  })
})

/**
 * The `title` event lands after `done` on a first exchange, carrying the
 * generated session title and (when written) project name. The stream folds
 * both straight into the caches, so the session list and the project rows
 * update without a refetch.
 */
describe("ChatPane live titles", () => {
  const PROJECT_ROW = {
    id: "p1",
    name: "Untitled project 1",
    effective_role: "owner" as const,
    instance_visible: false,
    via_admin: false,
    path_missing: false,
    name_is_default: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  }

  const seedProjectCaches = (client: QueryClient) => {
    // The harness client garbage-collects unobserved entries at once
    // (gcTime 0), and these seeds have no component reading them, so pin them.
    client.setQueryDefaults(keys.projectRoot(), { gcTime: Infinity })
    client.setQueryDefaults(keys.projects(), { gcTime: Infinity })
    client.setQueryData(keys.project("p1"), PROJECT_ROW)
    client.setQueryData(keys.projectsList({ limit: 100 }), {
      data: [PROJECT_ROW],
      meta: { count: 1, limit: 100, offset: 0, total: 1 },
    })
    // Lives under the same ["projects"] prefix with a row-less shape, so it
    // pins the title write's shape guard.
    client.setQueryData(keys.workflowStatus("p1"), WORKFLOW_STATUS)
  }

  const WORKFLOW_STATUS = {
    status: "ready",
    error: null,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    workflow_sha: null,
    branch: null,
  }

  it("applies the session title and project name from a title event with no refetch", async () => {
    const { client } = setup({ messages: [streamingMessage] })
    seedProjectCaches(client)
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    // The session detail must have landed, or the later refetch would race the
    // direct cache write this test is about.
    await waitFor(() =>
      expect(client.getQueryData(keys.agentSession("s1"))).toBeTruthy(),
    )
    const projectGets = () => http.requests.filter((r) => r.path.startsWith("/api/v1/projects")).length
    const before = projectGets()

    act(() => {
      const source = ScriptedEventSource.instances[0]
      source.emit({ event: "text-delta", delta: "Hello" })
      source.emit({
        event: "title",
        session_title: "Nordic grid study",
        project_name: "Nordic Grid 2040",
        project_id: "p1",
      })
      source.emit({ event: "done", outcome: "complete" })
    })

    // The caches are written directly on the event, before any refetch could
    // answer. (`done` separately invalidates the session, whose refetch returns
    // the server-persisted title in production.)
    const current = client.getQueryData<AgentSession>(keys.agentSession("s1"))
    expect(current?.name).toBe("Nordic grid study")
    const project = client.getQueryData<typeof PROJECT_ROW>(keys.project("p1"))
    expect(project?.name).toBe("Nordic Grid 2040")
    expect(project?.name_is_default).toBe(false)
    const list = client.getQueryData<{ data: (typeof PROJECT_ROW)[] }>(keys.projectsList({ limit: 100 }))
    expect(list?.data[0]?.name).toBe("Nordic Grid 2040")
    // The row-less entry under the same prefix passes through untouched.
    expect(client.getQueryData(keys.workflowStatus("p1"))).toEqual(WORKFLOW_STATUS)
    // No project request went out for the update.
    expect(projectGets()).toBe(before)
    expect(ScriptedEventSource.instances[0].closed).toBe(true)
  })

  it("ends complete and surfaces no error when done closes the stream with no title", async () => {
    ScriptedEventSource.script = [{ event: "text-delta", delta: "Hi" }, { event: "done", outcome: "complete" }]
    setup({ messages: [streamingMessage] })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(ScriptedEventSource.instances).toHaveLength(1)
    expect(ScriptedEventSource.instances[0].closed).toBe(true)
    expect(screen.queryByText(/connection to the assistant was lost/i)).toBeNull()
  })

  it("touches no project cache when the title event carries a null project name", async () => {
    const { client } = setup({ messages: [streamingMessage] })
    seedProjectCaches(client)
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    await waitFor(() =>
      expect(client.getQueryData(keys.agentSession("s1"))).toBeTruthy(),
    )

    act(() => {
      const source = ScriptedEventSource.instances[0]
      source.emit({ event: "title", session_title: "Nordic grid study", project_name: null, project_id: "p1" })
      source.emit({ event: "done", outcome: "complete" })
    })

    const current = client.getQueryData<AgentSession>(keys.agentSession("s1"))
    expect(current?.name).toBe("Nordic grid study")
    const project = client.getQueryData<typeof PROJECT_ROW>(keys.project("p1"))
    expect(project?.name).toBe("Untitled project 1")
    expect(project?.name_is_default).toBe(true)
  })
})
