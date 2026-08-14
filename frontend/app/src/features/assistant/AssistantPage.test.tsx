/**
 * The assistant page's two branches that tsc cannot see: the agent switched off
 * server-side shows Denied instead of a broken chat, and once enabled the
 * sessions rail and composer render from the real hooks.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { Route, Routes } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import AssistantPage from "./AssistantPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
// The chat pane opens an EventSource once a session is active; jsdom has none.
vi.stubGlobal(
  "EventSource",
  class {
    close() {}
    addEventListener() {}
    removeEventListener() {}
  },
)

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const setup = ({ agentEnabled = true, path = "/assistant" } = {}) => {
  http.route("/api/v1/version/", { version: "1.0.0", demo_mode: false, runs_enabled: false, agent_enabled: agentEnabled })
  http.route("/api/v1/auth/me", { username: "alice", role: "user", permissions: [] })
  http.route("/api/v1/agent/sessions/", [
    { id: "s1", name: "chat", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" },
  ])
  http.route("/api/v1/agent/sessions/s1/messages", [])

  const Wrapper = wrapper(testQueryClient(), [path])
  render(
    <Wrapper>
      <AuthProvider>
        <Routes>
          <Route path="/assistant" element={<AssistantPage />} />
          <Route path="/assistant/:sessionId" element={<AssistantPage />} />
        </Routes>
      </AuthProvider>
    </Wrapper>,
  )
}

describe("AssistantPage", () => {
  it("shows Denied when the agent is not enabled", async () => {
    setup({ agentEnabled: false })
    expect(await screen.findByText(/not enabled/i)).toBeTruthy()
  })

  it("shows the empty state with no session open", async () => {
    setup({ agentEnabled: true })
    expect(await screen.findByText("chat")).toBeTruthy()
    expect(screen.getByText(/ask about your networks/i)).toBeTruthy()
  })

  it("lists sessions and shows the composer once a session is open", async () => {
    setup({ agentEnabled: true, path: "/assistant/s1" })
    expect(await screen.findByText("chat")).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
  })
})

/**
 * If a turn is orphaned server-side (process restart mid-turn), the messages
 * endpoint can keep answering with a message stuck at status "streaming" even
 * after the client has run that id's stream to completion once. Without the
 * finishedRef guard, the resume effect re-arms the same id on every refetch,
 * opening a fresh EventSource each time.
 */
describe("AssistantPage resume-loop guard", () => {
  class DoneEventSource {
    static instances: DoneEventSource[] = []
    url: string
    constructor(url: string) {
      this.url = url
      DoneEventSource.instances.push(this)
    }
    addEventListener(type: string, fn: (e: MessageEvent) => void) {
      // Answer as a finished turn on the next tick, same as a healed orphan would.
      if (type === "done") queueMicrotask(() => fn({ data: undefined } as MessageEvent))
    }
    removeEventListener() {}
    close() {}
  }

  beforeEach(() => {
    DoneEventSource.instances = []
    vi.stubGlobal("EventSource", DoneEventSource)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("arms a stuck streaming message at most once, even once refetch keeps returning it unchanged", async () => {
    http.route("/api/v1/version/", {
      version: "1.0.0",
      demo_mode: false,
      runs_enabled: false,
      agent_enabled: true,
    })
    http.route("/api/v1/auth/me", { username: "alice", role: "user", permissions: [] })
    http.route("/api/v1/agent/sessions/", [
      { id: "s1", name: "chat", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" },
    ])
    // Stands in for a refetch that never moves past "streaming": an orphaned
    // turn the backend hasn't healed yet, or a stale cache.
    http.route("/api/v1/agent/sessions/s1/messages", [
      {
        id: "m1",
        role: "assistant",
        parts: { version: 1, parts: [] },
        status: "streaming",
        created_at: "2026-01-01T00:00:00Z",
      },
    ])

    const Wrapper = wrapper(testQueryClient(), ["/assistant/s1"])
    render(
      <Wrapper>
        <AuthProvider>
          <Routes>
            <Route path="/assistant/:sessionId" element={<AssistantPage />} />
          </Routes>
        </AuthProvider>
      </Wrapper>,
    )

    await waitFor(() => expect(DoneEventSource.instances.length).toBe(1))
    // Let the done event, the refetch it triggers, and the resulting rerender
    // all settle before asserting no second connection snuck in.
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(DoneEventSource.instances.length).toBe(1)
  })
})
