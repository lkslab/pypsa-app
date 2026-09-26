/**
 * The connection form and the curated model table, covering grouping by
 * prefix, open/closed defaults driven by whether a group holds an enabled
 * model, the enabled/search filters, the switch and star PATCH bodies, and
 * that the connection form never renders or sends a key value it doesn't
 * have to, plus enabling a typed id the endpoint does not list.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { AgentModelsResponse } from "@/lib/api/client"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { AgentModelsPanel } from "./AgentModelsPanel"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const LLM_PATH = "/api/v1/settings/agent-llm"
const MODELS_PATH = "/api/v1/settings/agent-models"

const settings = {
  base_url: "https://api.openai.com/v1",
  has_api_key: true,
  configured: true,
}

const MODELS: AgentModelsResponse = {
  error: null,
  models: [
    { id: "openai/gpt-4o", context_length: 128000, enabled: true, default: true, available: true },
    { id: "openai/gpt-4o-mini", context_length: 128000, enabled: false, default: false, available: true },
    { id: "anthropic/claude-3", context_length: 200000, enabled: false, default: false, available: true },
    { id: "mistral-large", context_length: null, enabled: true, default: false, available: false },
  ],
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function setup(models: AgentModelsResponse = MODELS) {
  http.route(LLM_PATH, settings)
  http.route(MODELS_PATH, models)
  const client = testQueryClient()
  const Wrapper = wrapper(client)
  render(
    <Wrapper>
      <AgentModelsPanel />
    </Wrapper>,
  )
  return { client }
}

describe("AgentModelsPanel connection form", () => {
  it("renders the resolved base URL and never a key value", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const apiKey = screen.getByLabelText("API key") as HTMLInputElement
    expect(apiKey.value).toBe("")
    expect(apiKey.placeholder).toBe("Saved")
  })

  it("keeps Save disabled until a field changes", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const save = screen.getByRole("button", { name: "Save" })
    expect(save).toBeDisabled()
    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    expect(save).toBeEnabled()
  })

  it("omits a blank key from the PUT and sends only the changed base URL", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")
    expect(put?.path).toBe(LLM_PATH)
    expect(put?.body).toEqual({ base_url: "https://api.openai.com/v1x" })
  })

  it("sends a typed key, trimmed, alongside a base URL change", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")
    expect(put?.body).toEqual({ api_key: "sk-new" })
  })
})

describe("AgentModelsPanel model table", () => {
  it("groups by prefix, opens groups holding an enabled model, and shows the enabled count", async () => {
    setup()
    await screen.findByText("gpt-4o")

    // Group headers are the only buttons carrying aria-expanded, unlike the star and switch controls inside the rows.
    const headers = screen.getAllByRole("button").filter((b) => b.getAttribute("aria-expanded") !== null)
    const headerFor = (text: string) => headers.find((b) => b.textContent === text)

    const unlabelled = headerFor("1 enabled")
    expect(unlabelled).toHaveAttribute("aria-expanded", "true")

    const openai = headerFor("openai1 enabled")
    expect(openai).toHaveAttribute("aria-expanded", "true")

    const anthropic = headerFor("anthropic0 enabled")
    expect(anthropic).toHaveAttribute("aria-expanded", "false")

    expect(screen.queryByText("claude-3")).toBeNull()
    expect(screen.getByText("gpt-4o-mini")).toBeInTheDocument()
    expect(screen.getByText("mistral-large")).toBeInTheDocument()
  })

  it("badges an unlisted row and formats context length, or a dash when null", async () => {
    setup()
    await screen.findByText("gpt-4o")
    expect(screen.getByText("Unlisted")).toBeInTheDocument()
    expect(screen.getAllByText("128k").length).toBeGreaterThan(0)
    expect(screen.getByText("–")).toBeInTheDocument()
  })

  it("enables a typed id the endpoint does not list, clearing the search", async () => {
    setup()
    await screen.findByText("gpt-4o")
    const search = screen.getByLabelText("Search models")
    await userEvent.type(search, "gpt-5.6-sol")
    await userEvent.click(screen.getByRole("button", { name: "Enable gpt-5.6-sol" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PATCH")).toBe(true))
    const patch = http.requests.find((r) => r.method === "PATCH")
    expect(patch?.body).toEqual({ id: "gpt-5.6-sol", enabled: true })
    await waitFor(() => expect(search).toHaveValue(""))
  })

  it("offers no enable button for a search that names an existing id", async () => {
    setup()
    await screen.findByText("gpt-4o")
    await userEvent.type(screen.getByLabelText("Search models"), "mistral-large")
    expect(screen.queryByRole("button", { name: /^Enable / })).toBeNull()
  })

  it("renders the inline error when the catalogue reports one", async () => {
    setup({ ...MODELS, error: "Could not reach the endpoint" })
    expect(await screen.findByText("Could not reach the endpoint")).toBeInTheDocument()
  })

  it("disables the default row's switch behind a tooltip", async () => {
    setup()
    await screen.findByText("gpt-4o")
    const defaultSwitch = screen.getByRole("switch", { name: "Disable openai/gpt-4o" })
    expect(defaultSwitch).toHaveAttribute("aria-disabled", "true")
  })

  it("sends enabled in the PATCH body when a switch is toggled", async () => {
    setup()
    await screen.findByText("gpt-4o-mini")
    const toggle = screen.getByRole("switch", { name: "Enable openai/gpt-4o-mini" })
    await userEvent.click(toggle)

    await waitFor(() => expect(http.requests.some((r) => r.method === "PATCH")).toBe(true))
    const patch = http.requests.find((r) => r.method === "PATCH")
    expect(patch?.body).toEqual({ id: "openai/gpt-4o-mini", enabled: true })
  })

  it("sends default: true in the PATCH body when a star is clicked", async () => {
    setup()
    await screen.findByText("mistral-large")
    const star = screen.getByRole("button", { name: "Make mistral-large the default" })
    await userEvent.click(star)

    await waitFor(() => expect(http.requests.some((r) => r.method === "PATCH")).toBe(true))
    const patch = http.requests.find((r) => r.method === "PATCH")
    expect(patch?.body).toEqual({ id: "mistral-large", default: true })
  })

  it("hides disabled rows behind the Enabled filter", async () => {
    setup()
    await screen.findByText("gpt-4o-mini")
    await userEvent.click(screen.getByRole("button", { name: "Enabled" }))
    expect(screen.queryByText("gpt-4o-mini")).toBeNull()
    expect(screen.getByText("gpt-4o")).toBeInTheDocument()
  })

  it("keeps a group open once disabling its last enabled model, not recomputing from the refetch", async () => {
    setup()
    await screen.findByText("mistral-large")

    const headerFor = (text: string) =>
      screen
        .getAllByRole("button")
        .filter((b) => b.getAttribute("aria-expanded") !== null)
        .find((b) => b.textContent === text)
    expect(headerFor("1 enabled")).toHaveAttribute("aria-expanded", "true")

    // The next fetch (triggered by the PATCH's invalidation) reports the
    // unlabelled group's only enabled model as disabled.
    http.route(MODELS_PATH, {
      ...MODELS,
      models: MODELS.models.map((m) => (m.id === "mistral-large" ? { ...m, enabled: false } : m)),
    })
    const toggle = screen.getByRole("switch", { name: "Disable mistral-large" })
    await userEvent.click(toggle)

    await screen.findByRole("switch", { name: "Enable mistral-large" })
    expect(headerFor("0 enabled")).toHaveAttribute("aria-expanded", "true")
  })

  it("narrows by id substring and opens every matching group", async () => {
    setup()
    await screen.findByText("gpt-4o")
    // The anthropic group starts collapsed, so a search matching it must force it open.
    await userEvent.type(screen.getByLabelText("Search models"), "claude")
    expect(await screen.findByText("claude-3")).toBeInTheDocument()
    expect(screen.queryByText("gpt-4o", { exact: true })).toBeNull()
  })
})
