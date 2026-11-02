/**
 * One conversation end to end. Covers the composer and every way a turn can
 * render (markdown, tool calls, streaming, stopped, failed). The pane is the
 * only seam the chat components are tested through, hosted under `useSessionView`.
 */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MessagePart } from "@/lib/api/client"
import { useSessionView, type OutgoingMessage } from "@/lib/api/queries"
import { AuthProvider } from "@/stores/auth-provider"
import { clearChatDraft, sessionDraftKey } from "@/stores/chat-drafts"
import { useTabStore } from "@/workspace"
import type { components } from "@/lib/api/schema"
import {
  LIST_META,
  ME,
  RUN,
  stubClipboard,
  stubFetch,
  testQueryClient,
  VERSION,
  wrapper,
  type FetchStub,
  type RecordedRequest,
} from "@/test/query-harness"
import { ScriptedEventSource, settledFrame } from "@/test/scripted-event-source"
import { ChatPane } from "./ChatPane"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub
let restoreClipboard: (() => void) | undefined

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.reset()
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

const VIEW_PATH = "/api/v1/agent/sessions/s1"
/** Where a send posts; the pane never reads this path. */
const MESSAGES_PATH = `${VIEW_PATH}/messages`

/** A tool-call part as the backend's `part` event carries it, still without a result. */
const toolCall = (id: string, name: string, args: Record<string, unknown> = {}): MessagePart => ({
  type: "tool-call",
  id,
  name,
  args,
  summary: "",
})

const isSend = (r: RecordedRequest) => r.method === "POST" && r.path === MESSAGES_PATH

const viewGets = () => http.requests.filter((r) => r.method === "GET" && r.path === VIEW_PATH).length

const source = () => ScriptedEventSource.instances.at(-1)!

/** The mount's own requests have gone out: the view twice and the auth probe. */
const settled = async () => {
  await waitFor(() => {
    expect(viewGets()).toBe(2)
    expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true)
  })
}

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
type AgentSession = components["schemas"]["AgentSessionView"]
type TestMessage = AgentMessage

interface SetupOptions {
  messages?: TestMessage[]
  /** Fields of the routed view beyond its messages. */
  view?: Partial<AgentSession>
  runs?: components["schemas"]["RunResponse"][]
  agentModels?: string[]
  fill?: boolean
  initialMessage?: OutgoingMessage
  onInitialSent?: () => void
  role?: "admin" | "member"
  agent?: "ready" | "unconfigured"
}

const session = (over: Partial<AgentSession> = {}): AgentSession => ({
  id: "s1",
  name: "chat",
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  seq: "0",
  monitors: [],
  messages: [],
  ...over,
})

/** The pane under the view query, the seam the panel mounts it through. */
function Host({
  sessionId = "s1",
  fill,
  initialMessage,
  onInitialSent,
}: {
  sessionId?: string
  fill?: boolean
  initialMessage?: OutgoingMessage
  onInitialSent?: () => void
}) {
  const { data } = useSessionView(sessionId, "p1")
  return (
    <ChatPane sessionId={sessionId} view={data} fill={fill} initialMessage={initialMessage} onInitialSent={onInitialSent} />
  )
}

const setup = ({
  messages = [],
  view: viewFields,
  runs,
  agentModels = [],
  fill,
  initialMessage,
  onInitialSent,
  role,
  agent = "ready",
}: SetupOptions = {}) => {
  http.route("/api/v1/version/", { ...VERSION, agent, agent_models: agentModels })
  http.route("/api/v1/auth/me", role ? { ...ME, role } : ME)
  http.route(VIEW_PATH, session({ messages, ...viewFields }), 200)
  http.route("/api/v1/runs/", { data: runs ?? [], meta: LIST_META })

  const client = testQueryClient()
  const Wrapper = wrapper(client)
  const view = render(
    <Wrapper>
      <AuthProvider>
        <Host fill={fill} initialMessage={initialMessage} onInitialSent={onInitialSent} />
      </AuthProvider>
    </Wrapper>,
  )
  return { client, view, Wrapper }
}

const assistantMessage = (overrides: Partial<TestMessage> = {}): TestMessage => ({
  id: "m2",
  role: "assistant",
  parts: { version: 1, parts: [] },
  parts_seq: "0",
  active: true,
  status: "complete",
  created_at: "2026-08-17T09:30:00Z",
  ...overrides,
})

const userMessage = (text: string, overrides: Partial<TestMessage> = {}): TestMessage => ({
  id: "m1",
  role: "user",
  parts: { version: 1, parts: [{ type: "text", text }] },
  parts_seq: "0",
  active: true,
  status: "complete",
  created_at: "2026-08-17T09:29:00Z",
  ...overrides,
})

const eventMessage = (overrides: Partial<TestMessage> = {}): TestMessage => ({
  id: "e1",
  role: "event",
  parts: { version: 1, parts: [{ type: "text", text: "Run finished" }] },
  parts_seq: "0",
  active: true,
  status: "complete",
  created_at: "2026-08-17T09:29:30Z",
  ...overrides,
})

/** A reply mid-stream in the view, which is the state a freshly sent turn reaches. */
const streamingMessage = assistantMessage({ id: "m2", status: "streaming" })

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

describe("ChatPane", () => {
  it("shows the composer for the session it was given", async () => {
    setup()
    expect(await screen.findByPlaceholderText(/ask/i)).toBeTruthy()
  })

  it("renders the monitor card from the view's monitors, and drops it on a monitors frame", async () => {
    setup({
      view: { monitors: [runMonitor()] },
      runs: [{ ...RUN, id: "run-1", status: "RUNNING", configfile: "cfg.yaml" }],
    })

    await screen.findByText("cfg.yaml")
    await settled()
    act(() => source().emit({ event: "monitors", monitors: [] }))

    await waitFor(() => expect(screen.queryByText("cfg.yaml")).toBeNull())
  })
})

describe("ChatPane skills", () => {
  const sendBodies = () => http.requests.filter(isSend).map((r) => r.body)

  it("opens a menu on a lone slash, and a pick arms the skill and strips the token", async () => {
    setup()
    const box = await screen.findByPlaceholderText(/ask/i)
    await userEvent.type(box, "/st")
    expect(await screen.findByRole("option", { name: /Study/ })).toBeTruthy()

    await userEvent.keyboard("{Enter}")
    expect(box).toHaveValue("")
    expect(screen.queryByRole("listbox")).toBeNull()
    expect(screen.getByRole("button", { name: "Study" })).toHaveAttribute("aria-pressed", "true")
  })

  it("picks from the menu with a click", async () => {
    setup()
    const box = await screen.findByPlaceholderText(/ask/i)
    await userEvent.type(box, "/")
    await userEvent.click(await screen.findByRole("option", { name: /Study/ }))
    expect(box).toHaveValue("")
    expect(screen.getByRole("button", { name: "Study" })).toHaveAttribute("aria-pressed", "true")
  })

  it("opens no menu for an unknown token, and sends it as plain text", async () => {
    setup()
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "/foo")
    expect(screen.queryByRole("listbox")).toBeNull()
    http.reply({ message_id: "m9" })
    await userEvent.keyboard("{Enter}")
    await waitFor(() => expect(sendBodies()).toEqual([{ content: "/foo", skill: null }]))
  })

  it("sends the armed skill with the text", async () => {
    setup()
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.click(screen.getByRole("button", { name: "Study" }))
    await userEvent.type(box, "Model Germany")
    http.reply({ message_id: "m9" })
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(sendBodies()).toEqual([{ content: "Model Germany", skill: "study" }]))
  })

  it("parses a typed /study command on submit without a pick", async () => {
    setup()
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "/study Model Germany")
    http.reply({ message_id: "m9" })
    await userEvent.keyboard("{Enter}")
    await waitFor(() => expect(sendBodies()).toEqual([{ content: "Model Germany", skill: "study" }]))
  })

  it("allows an empty send only while a skill is armed", async () => {
    setup()
    await settled()
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
    await userEvent.click(screen.getByRole("button", { name: "Study" }))
    const sendButton = screen.getByRole("button", { name: "Send" })
    expect(sendButton).toBeEnabled()
    http.reply({ message_id: "m9" })
    await userEvent.click(sendButton)
    await waitFor(() => expect(sendBodies()).toEqual([{ content: "", skill: "study" }]))
  })

  it("keeps the skill armed when the send fails", async () => {
    setup()
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.click(screen.getByRole("button", { name: "Study" }))
    await userEvent.type(box, "Model Germany")
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    await waitFor(() => expect(box).toBeEnabled())
    expect(box).toHaveValue("Model Germany")
    expect(screen.getByRole("button", { name: "Study" })).toHaveAttribute("aria-pressed", "true")
  })

  it("shows the chip on and disabled once the session has the skill loaded", async () => {
    setup({ view: { skills: ["study"] } })
    const chip = await screen.findByRole("button", { name: "Study on" })
    await waitFor(() => expect(chip).toBeDisabled())
    expect(chip).toHaveAttribute("aria-pressed", "true")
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

describe("ChatPane live turn", () => {
  const logo = () => document.querySelector('[data-slot="thinking-logo"]')!

  it("pulses the logo until the turn has something to show, then spins it once", async () => {
    setup({ messages: [streamingMessage] })
    await settled()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()

    act(() => source().emit({ event: "text-delta", message_id: "m2", delta: "Two networks." }))
    // The text and the spin start together.
    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.queryByRole("status", { name: "Thinking" })).toBeNull()
    expect(logo()).toHaveClass("animate-logo-spin")

    fireEvent.animationEnd(logo())
    expect(logo()).not.toHaveClass("animate-logo-spin")
  })

  it("finishes the spin after the turn hands over to its persisted row", async () => {
    setup({ messages: [streamingMessage] })
    await settled()

    act(() => {
      source().emit({ event: "text-delta", message_id: "m2", delta: "Done." })
      source().emit(settledFrame("m2", "complete", { parts: { version: 1, parts: [{ type: "text", text: "Done." }] } }))
    })
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull())
    expect(await screen.findByText("Done.")).toBeTruthy()
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })

    // Still mid-spin, a remount would have snapped it to rest.
    expect(logo()).toHaveClass("animate-logo-spin")
    fireEvent.animationEnd(logo())
    expect(logo()).not.toHaveClass("animate-logo-spin")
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
      { event: "part", message_id: "m2", index: 0, part: toolCall("t1", "list_networks", { limit: 5 }) },
      { event: "part", message_id: "m2", index: 1, part: toolCall("t2", "get_statistics", { metric: "capacity" }) },
    ]
    setup({ messages: [streamingMessage] })

    await screen.findByText("Tools used (2)")
    // The group stays collapsed, so the arguments are a click away.
    expect(screen.queryByText(/"limit": 5/)).toBeNull()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()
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

    expect(await screen.findByText(/interrupted by a server restart/i)).toBeTruthy()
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

  it("settles a streaming reply as stopped when its cancelled frame lands", async () => {
    ScriptedEventSource.script = [{ event: "text-delta", message_id: "m2", delta: "Partial" }]
    setup({ messages: [streamingMessage] })

    await screen.findByRole("button", { name: "Stop" })
    expect(await screen.findByText("Partial")).toBeTruthy()
    act(() =>
      source().emit(
        settledFrame("m2", "cancelled", {
          parts: { version: 1, parts: [{ type: "text", text: "Partial, saved" }] },
        }),
      ),
    )

    expect(await screen.findByText("Partial, saved")).toBeTruthy()
    expect(screen.getByText("Stopped")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()
    expect(ScriptedEventSource.instances).toHaveLength(1)
  })

  it("shows the failure's own text on a reply its error frame settles", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await screen.findByRole("button", { name: "Stop" })

    act(() => {
      source().emit(settledFrame("m2", "error", { failure: { kind: "timeout", message: "Turn timed out" } }))
    })

    expect(await screen.findByRole("button", { name: /retry/i })).toBeTruthy()
    expect(screen.getByText("Turn timed out")).toBeTruthy()
    expect(screen.queryByText(/something went wrong/i)).toBeNull()
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()
  })

  it("keeps Retry and the provider's text for a provider 5xx", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await screen.findByRole("button", { name: "Stop" })
    act(() => {
      source().emit(
        settledFrame("m2", "error", {
          failure: { kind: "provider", message: "The model provider is unavailable.", status: 503 },
        }),
      )
    })

    expect(await screen.findByRole("button", { name: /retry/i })).toBeTruthy()
    expect(screen.getByText("The model provider is unavailable.")).toBeTruthy()
    expect(screen.queryByText(/model settings/i)).toBeNull()
  })

  describe("a provider refusal of the model settings", () => {
    const REFUSAL = "status_code: 400, model_name: gpt-x, body: {'error': 'no such model'}"
    const refusal = { kind: "provider" as const, message: REFUSAL, status: 400 }

    const failTurn = async (role?: "admin") => {
      setup({ messages: [userMessage("hi"), streamingMessage], role })
      await screen.findByRole("button", { name: "Stop" })
      act(() => source().emit(settledFrame("m2", "error", { failure: refusal })))
      await screen.findByText(REFUSAL)
    }

    it("shows the provider's message with no Retry and links an admin to the model settings", async () => {
      await failTurn("admin")

      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      const link = await screen.findByRole("link", { name: "Check model settings" })
      expect(link).toHaveAttribute("href", "/admin/models")
      expect(link.className).toContain("border")
      expect(link.className).not.toContain("underline")
    })

    it("tells anyone else to ask an admin, with no link", async () => {
      await failTurn()

      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      expect(screen.getByText("Ask an admin to check the assistant's model settings")).toBeTruthy()
      expect(screen.queryByRole("link", { name: "Check model settings" })).toBeNull()
    })

    it("renders the refusal from a reloaded view the same way", async () => {
      setup({ messages: [userMessage("hi"), assistantMessage({ status: "error", failure: refusal })] })

      expect(await screen.findByText(REFUSAL)).toBeTruthy()
      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      expect(screen.getByText("Ask an admin to check the assistant's model settings")).toBeTruthy()
    })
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
    reply("a1", "First answer", { prompt_id: "u1" }),
    userMessage("Second question", { id: "u2" }),
    reply("a2", "Second answer", { prompt_id: "u2", ...last }),
  ]

  it("offers Regenerate only on the last completed reply", async () => {
    setup({ messages: thread() })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    expect(screen.getAllByRole("button", { name: "Regenerate" })).toHaveLength(1)
  })

  it("regenerates the last reply and shows the new one once its frame replaces the old by prompt_id", async () => {
    http.route(REGENERATE, { message_id: "a3" })
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await settled()

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "POST" && r.path === REGENERATE)).toBe(true))
    expect(http.requests.some(isSend)).toBe(false)

    // The new reply replaces the shown one for the same prompt, queued and live.
    act(() => source().emit({ event: "message", message: assistantMessage({ id: "a3", status: "queued", prompt_id: "u2" }) }))
    await waitFor(() => expect(screen.queryByText("Second answer")).toBeNull())
    expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
    expect(screen.getByText("First answer")).toBeTruthy()

    act(() => source().emit({ event: "text-delta", message_id: "a3", delta: "Third answer" }))
    expect(await screen.findByText("Third answer")).toBeTruthy()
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

  it("steps to the previous version with a PUT and shows the reply its frame swaps in", async () => {
    http.route(ACTIVE, null, 204)
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await settled()

    expect(await screen.findByText("2/2")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled()
    await userEvent.click(screen.getByRole("button", { name: "Previous version" }))

    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "PUT" && r.path === ACTIVE)?.body).toEqual({ index: 1 }),
    )
    act(() =>
      source().emit({
        event: "message",
        message: reply("a2b", "Older answer", { prompt_id: "u2", version_index: 1, version_count: 2 }),
      }),
    )

    expect(await screen.findByText("Older answer")).toBeTruthy()
    expect(screen.queryByText("Second answer")).toBeNull()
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

    await screen.findByRole("button", { name: "Stop" })
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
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

  it("offers no copy control on a stopped turn that only ran tools", async () => {
    const call = toolCall("t1", "write_report")
    ScriptedEventSource.script = [{ event: "part", message_id: "m2", index: 0, part: call }]
    setup({ messages: [streamingMessage] })

    await screen.findByRole("button", { name: "Stop" })
    await screen.findByText("Tools used (1)")
    act(() => source().emit(settledFrame("m2", "cancelled", { parts: { version: 1, parts: [call] } })))

    expect(await screen.findByText("Stopped")).toBeTruthy()
    expect(screen.queryByRole("button", { name: /copy/i })).toBeNull()
    expect(screen.getByText(/17 Aug/)).toBeTruthy()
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

  it("shows Stop once the sent turn's queued frame lands, and cancels the session with it", async () => {
    setup({ messages: [] })
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)

    http.reply({ message_id: "m9" })
    await userEvent.type(box, "hi{enter}")
    await waitFor(() => expect(http.requests.some(isSend)).toBe(true))
    await waitFor(() => expect(box).toHaveValue(""))
    // The send alone changes nothing on screen: the stream announces the turn.
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()

    act(() => {
      source().emit({ event: "message", message: userMessage("hi", { id: "u9" }) })
      source().emit({ event: "message", message: assistantMessage({ id: "m9", status: "queued", prompt_id: "u9" }) })
    })
    const stop = await screen.findByRole("button", { name: "Stop" })
    expect(screen.getByText("hi")).toBeTruthy()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()

    await userEvent.click(stop)
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/cancel"),
      ).toBe(true),
    )
  })

  it("clears on a send that lands and keeps the text on one that does not", async () => {
    setup({ messages: [] })
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)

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
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)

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
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)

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
    await userEvent.click(await screen.findByRole("button", { name: /retry/i }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.path === `${MESSAGES_PATH}/m2/regenerate`)).toBe(true),
    )
    expect(box).toHaveValue("A different thought")
  })

  describe("with no working model", () => {
    it("disables the composer and says so, linking an admin to the model settings", async () => {
      setup({ agent: "unconfigured", role: "admin" })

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
    }
    http.route("/api/v1/version/", VERSION)
    http.route("/api/v1/auth/me", ME)
    const Wrapper = wrapper(testQueryClient())
    const ui = (id: string) => (
      <Wrapper>
        <AuthProvider>
          <Host key={id} sessionId={id} />
        </AuthProvider>
      </Wrapper>
    )
    const view = render(ui(`${prefix}-a`))
    return { view, ui, a: `${prefix}-a`, b: `${prefix}-b` }
  }
  /** The mount's requests for one session have gone out, as `settled` checks for s1. */
  const settledFor = async (id: string) => {
    await waitFor(() => {
      expect(http.requests.filter((r) => r.method === "GET" && r.path === `/api/v1/agent/sessions/${id}`)).toHaveLength(2)
      expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true)
    })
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
    await settledFor(a)
    const box = screen.getByPlaceholderText(/ask/i)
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
    await settledFor(a)
    const box = screen.getByPlaceholderText(/ask/i)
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
    await settledFor(a)
    const box = screen.getByPlaceholderText(/ask/i)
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

  it("keeps the typed slash command in the draft when its send is rejected", async () => {
    const { view, ui, a } = mount("draft-rejected-skill")
    await settledFor(a)
    const box = screen.getByPlaceholderText(/ask/i)
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.type(box, "/study plan it")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path.endsWith(`${a}/messages`)),
      ).toBe(true),
    )

    view.unmount()
    render(ui(a))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("/study plan it")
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
          <Host fill />
        </AuthProvider>
      </Wrapper>,
    )
    await waitFor(() => expect(document.activeElement).toBe(box))
  })
})

describe("ChatPane initial message", () => {
  it("sends the handed-in message once on mount and reports it sent", async () => {
    const onInitialSent = vi.fn()
    setup({ messages: [], initialMessage: { content: "Kick this off", skill: null }, onInitialSent })

    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    expect(http.requests.find(isSend)?.body).toEqual({ content: "Kick this off", skill: null })
    expect(onInitialSent).toHaveBeenCalledTimes(1)

    // Typing re-renders the pane, so the ref guard must keep it from firing again.
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "more")
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(http.requests.filter(isSend)).toHaveLength(1)
    expect(onInitialSent).toHaveBeenCalledTimes(1)
  })

  it("leaves the composer text alone when handing off the initial message", async () => {
    setup({ messages: [], initialMessage: { content: "Kick this off", skill: null } })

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
    setup({ agentModels: ["model-a", "model-b"], role: "admin" })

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
