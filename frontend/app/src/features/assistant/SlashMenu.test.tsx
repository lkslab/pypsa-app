/**
 * The composer's `/`-triggered command menu, exercised through ChatPane, the
 * only place it is wired up. Typing `/study` opens it, selecting the entry
 * calls the deterministic activation endpoint and clears the composer, an
 * already-active skill shows disabled, Escape closes it, and any other text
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

const ACTIVATE_PATH = "/api/v1/agent/sessions/s1/skill"
const MESSAGES_PATH = "/api/v1/agent/sessions/s1/messages"

const session = (over: Partial<AgentSession> = {}): AgentSession => ({
  id: "s1",
  name: "chat",
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  skill_options: ["study", "playground"],
  monitors: [],
  live_message_id: null,
  ...over,
})

const setup = (sessionOverrides: Partial<AgentSession> = {}) => {
  http.route("/api/v1/version/", { ...VERSION, agent: "ready" as const, agent_models: [] })
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/agent/sessions/s1", session(sessionOverrides), 200)
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route("/api/v1/agent/sessions/s1/messages", [], 200)
  http.route(ACTIVATE_PATH, session({ ...sessionOverrides, active_skill: "study" }))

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
    expect(activation?.body).toEqual({ skill: "study" })
    await waitFor(() => expect(box).toHaveValue(""))
  })

  it("keeps the composer text when activation fails", async () => {
    setup()
    http.route(ACTIVATE_PATH, { detail: "Unknown skill" }, 422)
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
    setup({ active_skill: "study", skill_options: [] })
    await userEvent.type(await composer(), "/study")

    const option = await screen.findByRole("option", { name: /\/study/ })
    expect(option).toHaveAttribute("aria-disabled", "true")
    expect(option).toBeDisabled()

    await userEvent.click(option)
    expect(http.requests.some((r) => r.path === ACTIVATE_PATH)).toBe(false)
  })

  it("lists /playground and /analyse beside /study, /analyse disabled until the playground is on", async () => {
    setup()
    await userEvent.type(await composer(), "/")

    await screen.findByRole("listbox", { name: "Slash commands" })
    expect(screen.getByRole("option", { name: /\/playground/ })).not.toBeDisabled()
    const analyse = screen.getByRole("option", { name: /\/analyse/ })
    expect(analyse).toBeDisabled()

    await userEvent.click(analyse)
    expect(http.requests.some((r) => r.path === ACTIVATE_PATH)).toBe(false)
  })

  it("selecting /analyse in the playground posts a null skill", async () => {
    setup({ active_skill: "playground", skill_options: ["study", null] })
    // The placeholder follows the session once it has loaded.
    const box = await screen.findByPlaceholderText("Ask about a concept…")
    await userEvent.type(box, "/ana")
    await userEvent.click(await screen.findByRole("option", { name: /\/analyse/ }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === ACTIVATE_PATH)).toBe(
        true,
      ),
    )
    expect(http.requests.find((r) => r.path === ACTIVATE_PATH)?.body).toEqual({ skill: null })
    expect(screen.queryByRole("option", { name: /\/playground/ })).toBeNull()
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
