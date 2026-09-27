/**
 * The composer's `/`-triggered command menu, exercised through ChatPane, the
 * only place it is wired up. The session's `agent_options` are the switches
 * the server's table allows from its current agent: Bob's session offers
 * `/study` and `/playground`, the playground's `/study` and `/bob`, the
 * study none. Typing `/study` opens the menu, selecting the entry calls the
 * deterministic activation endpoint and clears the composer, Escape closes
 * it, and any other text shows no menu at all.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { useTabStore } from "@/stores/tabs"
import type { components } from "@/lib/api/schema"
import {
  LIST_META,
  ME,
  stubFetch,
  testQueryClient,
  VERSION,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import { ChatPane } from "./ChatPane"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

type AgentSession = components["schemas"]["AgentSessionResponse"]

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const ACTIVATE_PATH = "/api/v1/agent/sessions/s1/activate-agent"
const MESSAGES_PATH = "/api/v1/agent/sessions/s1/messages"

const STUDY = { name: "study", description: "a structured interview", default: false }
const PLAYGROUND = { name: "playground", description: "concepts on toy models", default: false }
const BOB = { name: "bob", description: "the main agent", default: true }
const AGENT_OPTIONS: AgentSession["agent_options"] = [STUDY, PLAYGROUND]

const session = (over: Partial<AgentSession> = {}): AgentSession => ({
  id: "s1",
  name: "chat",
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  monitors: [],
  live_message_id: null,
  active_agent: null,
  agent_options: AGENT_OPTIONS,
  ...over,
})

const setup = (sessionOverrides: Partial<AgentSession> = {}) => {
  http.route("/api/v1/version/", { ...VERSION, agent: "ready" as const, agent_models: [] })
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/agent/sessions/s1", session(sessionOverrides), 200)
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route("/api/v1/agent/sessions/s1/messages", [], 200)
  http.route(ACTIVATE_PATH, session({ ...sessionOverrides, active_agent: "study" }))

  const client = testQueryClient()
  const Wrapper = wrapper(client)
  render(
    <Wrapper>
      <AuthProvider>
        <ChatPane sessionId="s1" projectId="p1" />
      </AuthProvider>
    </Wrapper>,
  )
}

const composer = () => screen.findByPlaceholderText(/ask/i)

describe("SlashMenu", () => {
  it("opens when the composer starts with /study", async () => {
    setup()
    await userEvent.type(await composer(), "/study")

    expect(await screen.findByRole("listbox", { name: "Slash commands" })).toBeTruthy()
    expect(screen.getByRole("option", { name: /\/study/ })).toBeTruthy()
  })

  it("lists /study from the stubbed options when typing /stu", async () => {
    setup()
    await userEvent.type(await composer(), "/stu")

    expect(await screen.findByRole("listbox", { name: "Slash commands" })).toBeTruthy()
    expect(screen.getByRole("option", { name: /\/study/ })).toBeTruthy()
    expect(screen.queryByRole("option", { name: /\/playground/ })).toBeNull()
  })

  it("shows no menu when the text does not start with /", async () => {
    setup()
    await userEvent.type(await composer(), "hello")

    expect(screen.queryByRole("listbox")).toBeNull()
  })

  it("selecting /study calls the activation endpoint and clears the composer", async () => {
    setup()
    const box = await composer()
    await userEvent.type(box, "/study")
    await userEvent.click(screen.getByRole("option", { name: /\/study/ }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === ACTIVATE_PATH)).toBe(
        true,
      ),
    )
    const activation = http.requests.find((r) => r.path === ACTIVATE_PATH)
    expect(activation?.body).toEqual({ agent: "study" })
    await waitFor(() => expect(box).toHaveValue(""))
  })

  it("keeps the composer text when activation fails", async () => {
    setup()
    http.route(ACTIVATE_PATH, { detail: "Unknown agent" }, 422)
    const box = await composer()
    await userEvent.type(box, "/study")
    await userEvent.click(screen.getByRole("option", { name: /\/study/ }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === ACTIVATE_PATH)).toBe(
        true,
      ),
    )
    // Activation was refused, so the typed command survives for a retry.
    expect(box).toHaveValue("/study")
  })

  it("opens no menu when Bob is the only agent, as the packaged tree ships", async () => {
    setup({ active_agent: null, agent_options: [BOB] })
    await userEvent.type(await composer(), "/")

    expect(screen.queryByRole("listbox")).toBeNull()
  })

  it("offers no command once the study is on, since the study has no exit", async () => {
    setup({ active_agent: "study", agent_options: [] })
    await userEvent.type(await composer(), "/study")

    expect(screen.queryByRole("listbox")).toBeNull()
    expect(http.requests.some((r) => r.path === ACTIVATE_PATH)).toBe(false)
  })

  it("from the playground /bob switches back to the main agent", async () => {
    setup({ active_agent: "playground", agent_options: [STUDY, BOB] })
    await userEvent.type(await composer(), "/")

    expect(await screen.findByRole("option", { name: /\/study/ })).not.toBeDisabled()
    await userEvent.click(screen.getByRole("option", { name: /\/bob/ }))
    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === ACTIVATE_PATH)).toBe(
        true,
      ),
    )
    const activation = http.requests.find((r) => r.path === ACTIVATE_PATH)
    expect(activation?.body).toEqual({ agent: "bob" })
  })

  it("selects the highlighted entry on ArrowDown+Enter without submitting the composer", async () => {
    setup()
    const box = await composer()
    await userEvent.type(box, "/")
    await screen.findByRole("listbox", { name: "Slash commands" })

    await userEvent.keyboard("{ArrowDown}{Enter}")

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === ACTIVATE_PATH)).toBe(
        true,
      ),
    )
    expect(http.requests.some((r) => r.method === "POST" && r.path === MESSAGES_PATH)).toBe(false)
  })

  it("closes on Escape", async () => {
    setup()
    await userEvent.type(await composer(), "/study")
    expect(await screen.findByRole("listbox")).toBeTruthy()

    await userEvent.keyboard("{Escape}")
    expect(screen.queryByRole("listbox")).toBeNull()
  })
})
