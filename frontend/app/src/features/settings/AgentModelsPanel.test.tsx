/**
 * The connection form and the curated model table, covering grouping by
 * prefix, open/closed defaults driven by whether a group holds an enabled
 * model, the enabled/search filters, the switch and star PATCH bodies, and
 * that the connection form never renders or sends a key value it doesn't
 * have to, the decision connection's own fields, placeholders, test and the
 * way back to chat's, the probe badges, the visible Add model id field, the
 * starring warning and the no-default notice carrying the bootstrap refusal.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { toast } from "sonner"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { AgentConnectionTestResult, AgentModelsResponse } from "@/lib/api/client"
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
  decision_model: "openai/gpt-4o-mini" as string | null,
  decision_base_url: "https://openrouter.ai/api/v1",
  decision_has_api_key: false,
  decision_mirrors_chat: true,
}

/** The decision role on a saved key of its own. */
const standalone = { ...settings, decision_has_api_key: true, decision_mirrors_chat: false }

/** A naive-UTC timestamp (no trailing Z), the shape the backend serializes. */
const minutesAgo = (n: number) => new Date(Date.now() - n * 60_000).toISOString().replace("Z", "")

const PROBE_NONE = { probe_status: null, probe_message: null, probe_checked_at: null } as const

const MODELS: AgentModelsResponse = {
  error: null,
  bootstrap_refusal: null,
  models: [
    { id: "openai/gpt-4o", context_length: 128000, enabled: true, default: true, available: true, ...PROBE_NONE },
    { id: "openai/gpt-4o-mini", context_length: 128000, enabled: false, default: false, available: true, ...PROBE_NONE },
    { id: "anthropic/claude-3", context_length: 200000, enabled: false, default: false, available: true, ...PROBE_NONE },
    { id: "mistral-large", context_length: null, enabled: true, default: false, available: false, ...PROBE_NONE },
  ],
}

/** MODELS with `patch` merged onto the row `id`. */
const withRow = (id: string, patch: Partial<AgentModelsResponse["models"][number]>): AgentModelsResponse => ({
  ...MODELS,
  models: MODELS.models.map((m) => (m.id === id ? { ...m, ...patch } : m)),
})

let http: FetchStub

beforeEach(() => {
  vi.mocked(toast.warning).mockClear()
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

describe("AgentModelsPanel decision model", () => {
  it("renders the saved value and a blank save clears it with null", async () => {
    setup()
    const field = (await screen.findByLabelText("Decision model (optional)")) as HTMLInputElement
    await waitFor(() => expect(field.value).toBe("openai/gpt-4o-mini"))
    await userEvent.clear(field)
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    expect(http.requests.find((r) => r.method === "PUT")?.body).toEqual({ decision_model: null })
  })
})

describe("AgentModelsPanel decision connection", () => {
  const DECISION_TEST_PATH = "/api/v1/settings/agent-llm/test-decision"
  const DECISION_OK: AgentConnectionTestResult = { outcome: "ok", model_count: null, status_code: null, message: null }

  it("shows Same as chat while mirroring, with no way back needed", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const key = screen.getByLabelText("Decision API key") as HTMLInputElement
    expect(key.value).toBe("")
    expect(key.placeholder).toBe("Same as chat")
    expect(screen.getByLabelText("Decision base URL")).toHaveValue("https://openrouter.ai/api/v1")
    expect(screen.queryByRole("button", { name: "Use chat connection" })).toBeNull()
  })

  it("shows Saved on its own key and offers the way back to chat's connection", async () => {
    http.route(LLM_PATH, standalone)
    http.route(MODELS_PATH, MODELS)
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AgentModelsPanel />
      </Wrapper>,
    )
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const key = screen.getByLabelText("Decision API key") as HTMLInputElement
    expect(key.placeholder).toBe("Saved")
    await userEvent.click(screen.getByRole("button", { name: "Use chat connection" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    expect(http.requests.find((r) => r.method === "PUT")?.body).toEqual({ decision_base_url: null, decision_api_key: null })
  })

  it("sends a typed decision key, trimmed, and nothing else", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("Decision API key"), " sk-d ")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    expect(http.requests.find((r) => r.method === "PUT")?.body).toEqual({ decision_api_key: "sk-d" })
  })

  it("clears a blanked decision base URL with null", async () => {
    setup()
    const field = await screen.findByDisplayValue("https://openrouter.ai/api/v1")
    await userEvent.clear(field)
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    expect(http.requests.find((r) => r.method === "PUT")?.body).toEqual({ decision_base_url: null })
  })

  it("tests what a save would put in effect and renders its own ok line", async () => {
    setup()
    http.route(DECISION_TEST_PATH, DECISION_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("Decision API key"), " sk-d ")
    await userEvent.click(screen.getByRole("button", { name: "Test decisions" }))

    expect(await screen.findByRole("status")).toHaveTextContent("Decision model answered")
    expect(screen.getByRole("status")).toHaveClass("text-muted-foreground")
    const post = http.requests.find((r) => r.path === DECISION_TEST_PATH)
    expect(post?.method).toBe("POST")
    expect(post?.body).toEqual({ base_url: "https://openrouter.ai/api/v1", api_key: "sk-d" })
  })

  it("tests the connection in effect with an empty body when nothing is edited", async () => {
    setup()
    http.route(DECISION_TEST_PATH, { ...DECISION_OK, outcome: "key_rejected", status_code: 401, message: "bad key" })
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(screen.getByRole("button", { name: "Test decisions" }))

    const status = await screen.findByRole("status")
    expect(status).toHaveTextContent("Key rejected (401): bad key")
    expect(status).toHaveClass("text-warning")
    expect(http.requests.find((r) => r.path === DECISION_TEST_PATH)?.body).toEqual({})
  })

  it("disables the test without a saved decision model", async () => {
    http.route(LLM_PATH, { ...settings, decision_model: null })
    http.route(MODELS_PATH, MODELS)
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AgentModelsPanel />
      </Wrapper>,
    )
    await screen.findByDisplayValue("https://api.openai.com/v1")
    expect(screen.getByRole("button", { name: "Test decisions" })).toBeDisabled()
  })
})

const TEST_PATH = "/api/v1/settings/agent-llm/test"

const TEST_OK: AgentConnectionTestResult = {
  outcome: "ok",
  model_count: 12,
  status_code: null,
  message: null,
}

describe("AgentModelsPanel test connection", () => {
  const testButton = () => screen.getByRole("button", { name: "Test connection" })

  it("sends the typed URL and key, trimmed, and renders the ok line", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("API key"), " sk-typed ")
    await userEvent.click(testButton())

    expect(await screen.findByRole("status")).toHaveTextContent("Reachable · 12 models listed")
    expect(screen.getByRole("status")).not.toHaveTextContent("gpt-4o")
    expect(screen.getByRole("status")).toHaveClass("text-muted-foreground")
    const post = http.requests.find((r) => r.path === TEST_PATH)
    expect(post?.method).toBe("POST")
    expect(post?.body).toEqual({ base_url: "https://api.openai.com/v1", api_key: "sk-typed" })
  })

  it("omits a blank key", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    await screen.findByRole("status")
    expect(http.requests.find((r) => r.path === TEST_PATH)?.body).toEqual({
      base_url: "https://api.openai.com/v1",
    })
  })

  it.each([
    [0, "Reachable · 0 models listed"],
    [1, "Reachable · 1 model listed"],
  ])("reads a listing of %i as reachable", async (count, line) => {
    setup()
    http.route(TEST_PATH, { ...TEST_OK, model_count: count })
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    expect(await screen.findByRole("status")).toHaveTextContent(line)
    expect(screen.getByRole("status")).toHaveClass("text-muted-foreground")
  })

  it("disables the button while the base URL is blank", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.clear(screen.getByLabelText("Base URL"))
    expect(testButton()).toBeDisabled()
  })

  it.each([
    [{ ...TEST_OK, outcome: "unreachable", model_count: null, status_code: null, message: "timed out" }, "Unreachable: timed out"],
    [{ ...TEST_OK, outcome: "key_rejected", model_count: null, status_code: 401, message: "bad key" }, "Key rejected (401): bad key"],
  ] as const)("renders the %# failure line in warning colour", async (result, line) => {
    setup()
    http.route(TEST_PATH, result)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    const status = await screen.findByRole("status")
    expect(status).toHaveTextContent(line)
    expect(status).toHaveClass("text-warning")
  })

  it("clears the line when the URL or the key is edited", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    await screen.findByRole("status")
    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    expect(screen.queryByRole("status")).toBeNull()

    await userEvent.click(testButton())
    await screen.findByRole("status")
    await userEvent.type(screen.getByLabelText("API key"), "k")
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("clears the previous line when a re-test fails at the HTTP layer", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    await screen.findByRole("status")

    http.route(TEST_PATH, { detail: "boom" }, 500)
    await userEvent.click(testButton())
    await waitFor(() => expect(http.requests.filter((r) => r.path === TEST_PATH)).toHaveLength(2))
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull())
  })

  it("shows the test result from Save and still toasts saved", async () => {
    setup()
    const failing = { ...TEST_OK, outcome: "key_rejected", model_count: null, status_code: 403, message: "nope" }
    http.route(LLM_PATH, (r) => (r.method === "PUT" ? { ...settings, test: failing } : settings))
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(await screen.findByRole("status")).toHaveTextContent("Key rejected (403): nope")
    expect(screen.getByRole("status")).toHaveClass("text-warning")
    expect(toast.success).toHaveBeenCalledWith("Assistant settings saved")
    expect(screen.getByLabelText("API key")).toHaveValue("")
  })

  it("shows the starred row's re-probed badge after a key save", async () => {
    setup()
    let saved = false
    http.route(LLM_PATH, (r) => {
      if (r.method !== "PUT") return settings
      saved = true
      return { ...settings, test: TEST_OK }
    })
    http.route(MODELS_PATH, () =>
      saved ? withRow("openai/gpt-4o", { probe_status: "ok", probe_checked_at: minutesAgo(0) }) : MODELS,
    )
    await screen.findByText("gpt-4o")
    expect(screen.queryByText("Verified")).toBeNull()

    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(await screen.findByText("Verified")).toBeInTheDocument()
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

  it("badges a verified model with when it was checked", async () => {
    setup(withRow("openai/gpt-4o", { probe_status: "ok", probe_checked_at: minutesAgo(5) }))
    await screen.findByText("gpt-4o")
    expect(screen.getByText("Verified")).toBeInTheDocument()
    expect(screen.getByText("checked 5 minutes ago")).toBeInTheDocument()
  })

  it("badges a refused model with its message and check time", async () => {
    setup(
      withRow("mistral-large", {
        probe_status: "refused",
        probe_message: "model not found",
        probe_checked_at: minutesAgo(2),
      }),
    )
    await screen.findByText("mistral-large")
    expect(screen.getByText("Refused")).toBeInTheDocument()
    expect(screen.getByText("model not found")).toBeInTheDocument()
    expect(screen.getByText("checked 2 minutes ago")).toBeInTheDocument()
  })

  it("shows no probe badge for a model that was never probed", async () => {
    setup()
    await screen.findByText("gpt-4o")
    expect(screen.queryByText("Verified")).toBeNull()
    expect(screen.queryByText("Refused")).toBeNull()
  })

  it("warns when starring a model the provider refused", async () => {
    setup(withRow("mistral-large", { probe_status: "refused", probe_message: "model not found" }))
    await userEvent.click(await screen.findByRole("button", { name: "Make mistral-large the default" }))

    await waitFor(() => expect(toast.warning).toHaveBeenCalled())
    expect(vi.mocked(toast.warning).mock.calls[0][0]).toContain("mistral-large")
    expect(vi.mocked(toast.warning).mock.calls[0][0]).toContain("model not found")
  })

  it("does not warn when starring a model that was not refused", async () => {
    setup()
    await userEvent.click(await screen.findByRole("button", { name: "Make mistral-large the default" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PATCH")).toBe(true))
    expect(toast.warning).not.toHaveBeenCalled()
  })

  it("adds a typed model id the endpoint does not list, then clears the field", async () => {
    setup()
    await screen.findByText("gpt-4o")
    const field = screen.getByLabelText("Add model id")
    expect(field).toHaveAttribute("placeholder", "gpt-4o-mini")
    expect(screen.getByText("For a model the endpoint serves without listing it.")).toBeInTheDocument()
    const add = screen.getByRole("button", { name: "Enable model" })
    expect(add).toBeDisabled()

    await userEvent.type(field, "  gpt-5.6-sol ")
    await userEvent.click(add)

    await waitFor(() => expect(http.requests.some((r) => r.method === "PATCH")).toBe(true))
    expect(http.requests.find((r) => r.method === "PATCH")?.body).toEqual({ id: "gpt-5.6-sol", enabled: true })
    await waitFor(() => expect(field).toHaveValue(""))
  })

  it("adds on Enter and never from the search box", async () => {
    setup()
    await screen.findByText("gpt-4o")
    await userEvent.type(screen.getByLabelText("Search models"), "gpt-5.6-sol")
    expect(screen.queryByRole("button", { name: /^Enable gpt-5/ })).toBeNull()
    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)

    await userEvent.type(screen.getByLabelText("Add model id"), "gpt-5.6-sol{Enter}")
    await waitFor(() => expect(http.requests.some((r) => r.method === "PATCH")).toBe(true))
  })

  it("shows the bootstrap refusal while no model is the default", async () => {
    setup({
      error: null,
      models: MODELS.models.map((m) => ({ ...m, default: false })),
      bootstrap_refusal: { message: "model_not_found: gpt-4o", checked_at: minutesAgo(3) },
    })
    expect(await screen.findByText("No default model yet")).toBeInTheDocument()
    expect(screen.getByText(/model_not_found: gpt-4o/)).toBeInTheDocument()
    expect(screen.getByText(/checked 3 minutes ago/)).toBeInTheDocument()
  })

  it("shows no notice when a default exists, even with a stale refusal", async () => {
    setup({ ...MODELS, bootstrap_refusal: { message: "old refusal", checked_at: minutesAgo(3) } })
    await screen.findByText("gpt-4o")
    expect(screen.queryByText("No default model yet")).toBeNull()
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
