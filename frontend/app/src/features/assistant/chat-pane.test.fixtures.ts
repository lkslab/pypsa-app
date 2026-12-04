/** Shared setup of the ChatPane test files: routed session, host, and message builders. */
import { createElement, useEffect, useState } from "react"
import { waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, vi } from "vitest"
import type { AnswerPart, MessagePart, Question } from "@/lib/api/types"
import { useSessionView } from "@/lib/api/queries"
import { clearChatDraft, sessionDraftKey } from "./drafts"
import { useTabStore } from "@/workspace"
import type { components } from "@/lib/api/schema"
import {
  LIST_META,
  ME,
  stubFetch,
  renderApp,
  VERSION,
  type FetchStub,
  type RecordedRequest,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { ChatPane } from "./ChatPane"

export let http: FetchStub
let restoreClipboard: (() => void) | undefined

/** Registers the per-test setup and teardown every ChatPane file shares. */
export function installChatPaneLifecycle() {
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
}

export const setRestoreClipboard = (restore: () => void) => {
  restoreClipboard = restore
}

export const VIEW_PATH = "/api/v1/agent/sessions/s1"
/** Where a send posts; the pane never reads this path. */
export const MESSAGES_PATH = `${VIEW_PATH}/messages`

/** A tool-call part as the backend's `part` event carries it, still without a result. */
export const toolCall = (
  id: string,
  name: string,
  args: Record<string, unknown> = {},
): MessagePart => ({
  type: "tool-call",
  id,
  name,
  args,
  summary: "",
})

export const isSend = (r: RecordedRequest) => r.method === "POST" && r.path === MESSAGES_PATH

export const viewGets = () =>
  http.requests.filter((r) => r.method === "GET" && r.path === VIEW_PATH).length

export const source = () => ScriptedEventSource.instances.at(-1)!

/** The mount's own requests have gone out: the view twice and the auth probe. */
export const settled = async () => {
  await waitFor(() => {
    expect(viewGets()).toBe(2)
    expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true)
  })
}

/** Holds one path's (optionally one method's) response back so its pending state is observable. */
export const holdBack = (path: string, ms = 150, method?: string) => {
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

export type AgentMessage = components["schemas"]["AgentMessageResponse"]
export type AgentSession = components["schemas"]["AgentSessionView"]
export type TestMessage = AgentMessage

export interface SetupOptions {
  messages?: TestMessage[]
  /** Fields of the routed view beyond its messages. */
  view?: Partial<AgentSession>
  runs?: components["schemas"]["RunResponse"][]
  agentModels?: string[]
  fill?: boolean
  modelManagement?: "admin_page" | "settings_dialog" | null
  agent?: "ready" | "unconfigured"
}

export const session = (over: Partial<AgentSession> = {}): AgentSession => ({
  id: "s1",
  name: "chat",
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  seq: "0",
  monitors: [],
  messages: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  ...over,
})

/** The pane under the view query, the seam the panel mounts it through. */
export function Host({ sessionId = "s1", fill }: { sessionId?: string; fill?: boolean }) {
  const { data } = useSessionView(sessionId, "p1")
  return createElement(ChatPane, { sessionId, projectId: "p1", view: data, fill })
}

/** Flips `fill` on the mounted pane in place, as the panel does when it grows. */
export let setFill: (fill: boolean) => void = () => {}

function FillHost({ initial }: { initial?: boolean }) {
  const [fill, set] = useState(initial)
  useEffect(() => {
    setFill = set
  }, [])
  return createElement(Host, { fill })
}

export const setup = ({
  messages = [],
  view: viewFields,
  runs,
  agentModels = [],
  fill,
  modelManagement = null,
  agent = "ready",
}: SetupOptions = {}) => {
  http.route("/api/v1/version/", {
    ...VERSION,
    agent,
    agent_models: agentModels,
    model_management: modelManagement,
  })
  http.route("/api/v1/auth/me", ME)
  http.route(VIEW_PATH, session({ messages, ...viewFields }), 200)
  http.route("/api/v1/runs/", { data: runs ?? [], meta: LIST_META })
  for (const run of runs ?? []) http.route(`/api/v1/runs/${run.id}`, run, 200)

  const view = renderApp(createElement(FillHost, { initial: fill }), { stub: http })
  return { client: view.client, view }
}

export const assistantMessage = (overrides: Partial<TestMessage> = {}): TestMessage => ({
  id: "m2",
  role: "assistant",
  parts: { version: 1, parts: [] },
  parts_seq: "0",
  active: true,
  status: "complete",
  created_at: "2026-08-17T09:30:00Z",
  ...overrides,
})

export const userMessage = (text: string, overrides: Partial<TestMessage> = {}): TestMessage => ({
  id: "m1",
  role: "user",
  parts: { version: 1, parts: [{ type: "text", text }] },
  parts_seq: "0",
  active: true,
  status: "complete",
  created_at: "2026-08-17T09:29:00Z",
  ...overrides,
})

export const eventMessage = (overrides: Partial<TestMessage> = {}): TestMessage => ({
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
export const streamingMessage = assistantMessage({ id: "m2", status: "streaming" })

export type Monitor = components["schemas"]["MonitorResponse"]

export const runMonitor = (over: Partial<Monitor> = {}): Monitor => ({
  id: "mon-1",
  kind: "run",
  subject_id: "run-1",
  name: "cfg.yaml",
  state: "armed",
  started_at: "2026-08-17T09:00:00Z",
  run_status: "RUNNING",
  ...over,
})

/** An assistant row ending in a batch of questions, after its text. */
export const askMessage = (
  questions: Question[],
  overrides: Partial<TestMessage> = {},
): TestMessage =>
  assistantMessage({
    parts: {
      version: 1,
      parts: [
        { type: "text", text: "A few questions first." },
        { type: "ask", questions },
      ],
    },
    ...overrides,
  })

/** A user row of answers ahead of an optional text. */
export const answerMessage = (
  answers: Omit<AnswerPart, "type">[],
  text?: string,
  overrides: Partial<TestMessage> = {},
): TestMessage =>
  userMessage("", {
    id: "m3",
    created_at: "2026-08-17T09:31:00Z",
    parts: {
      version: 1,
      parts: [
        ...answers.map((a): AnswerPart => ({ type: "answer", ...a })),
        ...(text ? [{ type: "text" as const, text }] : []),
      ],
    },
    ...overrides,
  })

type ChoiceQuestion = Extract<Question, { kind: "choice" }>
type NumberQuestion = Extract<Question, { kind: "number" }>
type TextQuestion = Extract<Question, { kind: "text" }>

export const choiceCard: ChoiceQuestion = {
  id: "q1",
  key: "scope",
  position: 1,
  total: 3,
  kind: "choice",
  question: "Which scope?",
  hint: null,
  multiple: false,
  options: [
    {
      value: "eu",
      label: "Europe",
      detail: "All EU countries",
      default: true,
    },
    { value: "de", label: "Germany", detail: null, default: false },
  ],
}

export const numberCard: NumberQuestion = {
  id: "q2",
  key: "horizons",
  position: 2,
  total: 3,
  kind: "number",
  question: "Which horizons?",
  hint: null,
  unit: "MW",
  presets: [],
  fields: [
    { name: "y2030", label: "2030", default: null },
    { name: "y2040", label: "2040", default: null },
  ],
}

export const textCard: TextQuestion = {
  id: "q3",
  key: "extras",
  position: 3,
  total: 3,
  kind: "text",
  question: "Anything else?",
  hint: null,
  readings: ["Keep it simple", "Add storage"],
}

export const threeCardBatch: Question[] = [choiceCard, numberCard, textCard]
