/**
 * Render-cost regression, separate from ChatPane.test.tsx's behavioural
 * coverage: a message once rendered must not re-render again while a later
 * reply streams. `ChatMessage` is mocked so each render can be counted per
 * message id without caring what it draws.
 */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { useSessionView } from "@/lib/api/queries"
import { LIST_META, VERSION, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { partsText, type TurnView } from "./turn"

const { renderCounts, lastViews, lastProps } = vi.hoisted(() => ({
  renderCounts: new Map<string, number>(),
  lastViews: new Map<string, TurnView>(),
  lastProps: new Map<string, Record<string, unknown>>(),
}))

// Mirrors the real module's `memo(...)` wrapping: mocking away the component
// but not the memoization would make the test pass on prop-identity alone,
// which is exactly the behavior under test.
vi.mock("./ChatMessage", async () => {
  const { memo } = await import("react")
  return {
    ChatMessage: memo((props: { view: TurnView } & Record<string, unknown>) => {
      renderCounts.set(props.view.id, (renderCounts.get(props.view.id) ?? 0) + 1)
      lastViews.set(props.view.id, props.view)
      lastProps.set(props.view.id, props)
      return null
    }),
  }
})

const { ChatPane } = await import("./ChatPane")

type AgentMessage = components["schemas"]["AgentMessageResponse"]
type AgentSession = components["schemas"]["AgentSessionView"]
type TestMessage = AgentMessage

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
  renderCounts.clear()
  lastViews.clear()
  lastProps.clear()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const VIEW_PATH = "/api/v1/agent/sessions/s1"

const userMessage = (id: string, text: string): TestMessage => ({
  id,
  role: "user",
  parts: { version: 1, parts: [{ type: "text", text }] },
  parts_seq: "0",
  active: true,
  status: "complete",
  created_at: "2026-08-17T09:29:00Z",
})

const assistantMessage = (
  id: string,
  text: string,
  status: TestMessage["status"] = "complete",
): TestMessage => ({
  id,
  role: "assistant",
  parts: { version: 1, parts: text ? [{ type: "text", text }] : [] },
  parts_seq: "0",
  active: true,
  status,
  created_at: "2026-08-17T09:30:00Z",
})

const view = (
  messages: TestMessage[] = [
    userMessage("u1", "First question"),
    assistantMessage("a1", "First answer"),
    assistantMessage("live-1", "", "streaming"),
  ],
): AgentSession => ({
  id: "s1",
  name: "chat",
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  seq: "0",
  monitors: [],
  messages,
  cost: { amount: 0, currency: "EUR", unpriced: [] },
})

const settledMessages = (): TestMessage[] => [
  userMessage("u1", "First question"),
  { ...assistantMessage("a1", "First answer"), version_index: 1, version_count: 2 },
]

function Host() {
  const { data } = useSessionView("s1", "p1")
  return <ChatPane sessionId="s1" projectId="p1" view={data} />
}

const setup = (messages?: TestMessage[]) => {
  http.route("/api/v1/version/", { ...VERSION, agent: "ready" as const, agent_models: [] })
  http.route(VIEW_PATH, view(messages), 200)
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })

  return renderApp(<Host />, { stub: http })
}

describe("ChatPane render cost", () => {
  it("stops re-rendering persisted messages once a reply is streaming", async () => {
    setup()

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    await waitFor(() => expect(renderCounts.get("u1")).toBeGreaterThan(0))
    await waitFor(() => expect(renderCounts.get("a1")).toBeGreaterThan(0))
    // Let the query fetch and the stream's snapshot land and merge first.
    await waitFor(() =>
      expect(http.requests.filter((r) => r.method === "GET" && r.path === VIEW_PATH)).toHaveLength(
        2,
      ),
    )
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

    const before = { u1: renderCounts.get("u1"), a1: renderCounts.get("a1") }

    const source = ScriptedEventSource.instances[0]
    for (let i = 0; i < 5; i++) {
      act(() => source.emit({ event: "text-delta", message_id: "live-1", delta: `chunk${i} ` }))
      // One flush-timer tick (100ms) so the live row actually re-renders.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 120))
      })
    }

    // The live row keeps re-rendering every flush - proof the test would
    // have caught a memoization that silently stopped updating anything.
    expect(renderCounts.get("live-1")).toBeGreaterThan(1)
    // ...and actually carries the last chunk streamed in, not a stale snapshot.
    const liveText = partsText(lastViews.get("live-1")?.parts ?? [])
    expect(liveText).toContain("chunk4")
    // The persisted messages, untouched by the stream, must not have re-rendered.
    expect(renderCounts.get("u1")).toBe(before.u1)
    expect(renderCounts.get("a1")).toBe(before.a1)
  })

  it("keeps persisted rows and the last reply's callbacks stable across a composer keystroke", async () => {
    setup(settledMessages())

    await waitFor(() => expect(lastProps.get("a1")?.onSetVersion).toBeDefined())
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

    const before = { u1: renderCounts.get("u1"), a1: renderCounts.get("a1") }
    const { canRegenerate, canSetVersion, onRegenerate, onSetVersion } = lastProps.get("a1") ?? {}
    expect(canRegenerate).toBe(true)
    expect(canSetVersion).toBe(true)
    expect(onRegenerate).toBeDefined()
    expect(onSetVersion).toBeDefined()

    await userEvent.type(screen.getByPlaceholderText(/ask/i), "x")

    expect(renderCounts.get("u1")).toBe(before.u1)
    expect(renderCounts.get("a1")).toBe(before.a1)
    expect(lastProps.get("a1")?.onRegenerate).toBe(onRegenerate)
    expect(lastProps.get("a1")?.onSetVersion).toBe(onSetVersion)
  })

  it("keeps the real ChatMessage export memoized", async () => {
    // The suite above mocks ChatMessage away entirely, mirroring its memo()
    // wrapping only in the mock - which would keep passing if the real
    // export ever lost that wrapping. Check the actual module instead.
    const actual = await vi.importActual<typeof import("./ChatMessage")>("./ChatMessage")
    expect(actual.ChatMessage.$$typeof).toBe(Symbol.for("react.memo"))
  })
})
