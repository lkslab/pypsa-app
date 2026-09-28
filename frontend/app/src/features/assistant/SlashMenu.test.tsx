/**
 * The composer's `/`-triggered command menu, exercised through ChatPane, the
 * only place it is wired up. Typing `/study` opens it, selecting the entry
 * calls the deterministic activation endpoint and clears the composer, an
 * already-active agent shows disabled, Escape closes it, and any other text
 * shows no menu at all.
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

const AGENT_OPTIONS: AgentSession["agent_options"] = [
  { name: "consultant", description: "General PyPSA-Eur guidance", default: true },
  { name: "study", description: "Turn this session into a guided PyPSA-Eur study", default: false },
]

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
    expect(screen.queryByRole("option", { name: /\/consultant/ })).toBeNull()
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

  it("shows an already-active study as active and disabled, and does not re-activate it", async () => {
    setup({ active_agent: "study" })
    await userEvent.type(await composer(), "/study")

    const option = await screen.findByRole("option", { name: /\/study/ })
    expect(option).toHaveAttribute("aria-disabled", "true")
    expect(option).toBeDisabled()

    await userEvent.click(option)
    expect(http.requests.some((r) => r.path === ACTIVATE_PATH)).toBe(false)
  })

  it("with active_agent 'study' the study entry is disabled and /consultant is selectable", async () => {
    setup({ active_agent: "study" })
    await userEvent.type(await composer(), "/")

    const study = await screen.findByRole("option", { name: /\/study/ })
    expect(study).toBeDisabled()
    const consultant = screen.getByRole("option", { name: /\/consultant/ })
    expect(consultant).not.toBeDisabled()

    await userEvent.click(consultant)
    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === ACTIVATE_PATH)).toBe(
        true,
      ),
    )
    const activation = http.requests.find((r) => r.path === ACTIVATE_PATH)
    expect(activation?.body).toEqual({ agent: "consultant" })
  })

  it("with active_agent null the default option's entry is disabled", async () => {
    setup({ active_agent: null })
    await userEvent.type(await composer(), "/")

    const consultant = await screen.findByRole("option", { name: /\/consultant/ })
    expect(consultant).toHaveAttribute("aria-disabled", "true")
    expect(consultant).toBeDisabled()
    const study = screen.getByRole("option", { name: /\/study/ })
    expect(study).not.toBeDisabled()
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
