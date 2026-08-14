/**
 * The assistant page's two branches that tsc cannot see: the agent switched off
 * server-side shows Denied instead of a broken chat, and once enabled the
 * sessions rail and composer render from the real hooks.
 */
import { render, screen } from "@testing-library/react"
import { Route, Routes } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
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
