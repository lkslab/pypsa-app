/**
 * The connection form and the curated model table, covering grouping by
 * prefix, open/closed defaults driven by whether a group holds an enabled
 * model, the enabled/search filters, the switch and star PATCH bodies, and
 * that the connection form never renders or sends a key value it doesn't
 * have to, the probe badges, the visible Add model id field, the starring
 * warning and the no-default notice carrying the bootstrap refusal.
 */
import { QueryClientProvider } from "@tanstack/react-query"
import { act, renderHook, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type {
  AgentConnectionTestResult,
  AgentModelsResponse,
  InstanceSettingsResponse,
  SettingField,
} from "@/lib/api/types"
import { apiRequests, renderApp, stubFetch, toasts, type FetchStub } from "@/test/query-harness"
import { useWriteSetting } from "@/lib/api/queries"
import { AgentModelsPanel } from "./AgentModelsPanel"

const LIST_PATH = "/api/v1/settings/instance"
const BASE_PATH = `${LIST_PATH}/agent_llm_base_url`
const KEY_PATH = `${LIST_PATH}/agent_llm_api_key`
const MODELS_PATH = "/api/v1/settings/agent-models"

const field = (name: string, patch: Partial<SettingField> = {}): SettingField => ({
  name,
  label: name,
  env_var: `PYPSA_APP_${name.toUpperCase()}`,
  category: "Assistant",
  description: "",
  control: "string",
  options: null,
  nullable: true,
  editable: "live",
  scope: "both",
  source: "default",
  value: null,
  default: null,
  is_set: false,
  locked: false,
  pending_restart: false,
  ...patch,
})

const BASE_FIELD = field("agent_llm_base_url", {
  value: "https://api.openai.com/v1",
  source: "override",
})
const KEY_FIELD = field("agent_llm_api_key", { control: "secret", is_set: true })

const listing = (fields: SettingField[]): InstanceSettingsResponse => ({
  categories: ["Assistant"],
  fields,
})

/** A naive-UTC timestamp (no trailing Z), the shape the backend serializes. */
const minutesAgo = (n: number) => new Date(Date.now() - n * 60_000).toISOString().replace("Z", "")

const PROBE_NONE = { probe_status: null, probe_message: null, probe_checked_at: null } as const

const MODELS: AgentModelsResponse = {
  error: null,
  bootstrap_refusal: null,
  models: [
    {
      id: "openai/gpt-4o",
      context_length: 128000,
      enabled: true,
      default: true,
      available: true,
      ...PROBE_NONE,
    },
    {
      id: "openai/gpt-4o-mini",
      context_length: 128000,
      enabled: false,
      default: false,
      available: true,
      ...PROBE_NONE,
    },
    {
      id: "anthropic/claude-3",
      context_length: 200000,
      enabled: false,
      default: false,
      available: true,
      ...PROBE_NONE,
    },
    {
      id: "mistral-large",
      context_length: null,
      enabled: true,
      default: false,
      available: false,
      ...PROBE_NONE,
    },
  ],
}

/** MODELS with `patch` merged onto the row `id`. */
const withRow = (
  id: string,
  patch: Partial<AgentModelsResponse["models"][number]>,
): AgentModelsResponse => ({
  ...MODELS,
  models: MODELS.models.map((m) => (m.id === id ? { ...m, ...patch } : m)),
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function setup(
  models: AgentModelsResponse = MODELS,
  fields: SettingField[] = [BASE_FIELD, KEY_FIELD],
) {
  http.route(LIST_PATH, listing(fields))
  http.route(MODELS_PATH, models)
  const { client } = renderApp(<AgentModelsPanel />, { stub: http })
  return { client }
}

const puts = () => apiRequests(http).filter((r) => r.method === "PUT")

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
    http.route(BASE_PATH, BASE_FIELD)
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]?.path).toBe(BASE_PATH)
    expect(puts()[0]?.body).toEqual({ value: "https://api.openai.com/v1x" })
  })

  it("writes the base URL before the key, then tests the saved values", async () => {
    setup()
    http.route(BASE_PATH, { ...BASE_FIELD, value: "https://x.test/v1" })
    http.route(KEY_PATH, KEY_FIELD)
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const base = screen.getByLabelText("Base URL")
    await userEvent.clear(base)
    await userEvent.type(base, "https://x.test/v1")
    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(await screen.findByRole("status")).toHaveTextContent("Reachable")
    expect(puts().map((r) => r.path)).toEqual([BASE_PATH, KEY_PATH])
    expect(apiRequests(http).find((r) => r.path === TEST_PATH)?.body).toEqual({
      base_url: "https://x.test/v1",
      api_key: "sk-new",
    })
  })

  it("shows a refused write under its input and runs no test", async () => {
    setup()
    http.route(BASE_PATH, { detail: "agent_llm_base_url: must be an http(s) URL" }, 422)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(await screen.findByText("must be an http(s) URL")).toBeInTheDocument()
    expect(screen.getByLabelText("Base URL")).toHaveValue("https://api.openai.com/v1x")
    expect(apiRequests(http).some((r) => r.path === TEST_PATH)).toBe(false)
    expect(toasts()).toHaveLength(0)
  })

  it("renders a pinned key disabled with its lock and writes only the base URL", async () => {
    setup(MODELS, [BASE_FIELD, { ...KEY_FIELD, source: "env", locked: true }])
    http.route(BASE_PATH, { ...BASE_FIELD, value: "https://x.test/v1" })
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    expect(screen.getByLabelText("API key")).toBeDisabled()
    expect(
      screen.getByLabelText("Locked: Set by PYPSA_APP_AGENT_LLM_API_KEY in the environment"),
    ).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    await screen.findByRole("status")
    expect(puts().map((r) => r.path)).toEqual([BASE_PATH])
  })

  it("follows a base URL written elsewhere without a refetch", async () => {
    const { client } = setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const before = apiRequests(http).filter((r) => r.path === LIST_PATH).length
    http.route(BASE_PATH, { ...BASE_FIELD, value: "https://other.test/v1" })
    const { result } = renderHook(() => useWriteSetting(), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    })
    await act(() =>
      result.current.mutateAsync({ name: "agent_llm_base_url", value: "https://other.test/v1" }),
    )
    expect(await screen.findByDisplayValue("https://other.test/v1")).toBeInTheDocument()
    expect(apiRequests(http).filter((r) => r.path === LIST_PATH)).toHaveLength(before)
  })

  it("sends a typed key, trimmed, alone when the base URL is untouched", async () => {
    setup()
    http.route(KEY_PATH, KEY_FIELD)
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]?.path).toBe(KEY_PATH)
    expect(puts()[0]?.body).toEqual({ value: "sk-new" })
  })
})

const TEST_PATH = "/api/v1/settings/agent-llm/test"

const TEST_OK: AgentConnectionTestResult = {
  outcome: "ok",
  model_count: 12,
  status_code: null,
  message: null,
}

describe("AgentModelsPanel catalogue refresh", () => {
  const refreshes = () =>
    apiRequests(http).filter((r) => r.path === MODELS_PATH && r.url.includes("refresh=true"))
  const lastIndex = (path: string) => apiRequests(http).findLastIndex((r) => r.path === path)

  it("refreshes once after both writes when saving both fields", async () => {
    setup()
    http.route(BASE_PATH, { ...BASE_FIELD, value: "https://x.test/v1" })
    http.route(KEY_PATH, KEY_FIELD)
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await waitFor(() => expect(refreshes()).toHaveLength(1))
    const base = screen.getByLabelText("Base URL")
    await userEvent.clear(base)
    await userEvent.type(base, "https://x.test/v1")
    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    await waitFor(() => expect(refreshes()).toHaveLength(2))
    await screen.findByRole("status")
    expect(refreshes()).toHaveLength(2)
    const firstRefreshAfter = apiRequests(http).findLastIndex(
      (r) => r.path === MODELS_PATH && r.url.includes("refresh=true"),
    )
    expect(firstRefreshAfter).toBeGreaterThan(lastIndex(KEY_PATH))
    expect(firstRefreshAfter).toBeGreaterThan(lastIndex(BASE_PATH))
  })

  it("still refreshes when the key is refused after the base URL was written", async () => {
    setup()
    http.route(BASE_PATH, { ...BASE_FIELD, value: "https://x.test/v1" })
    http.route(KEY_PATH, { detail: "agent_llm_api_key: invalid" }, 422)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await waitFor(() => expect(refreshes()).toHaveLength(1))
    const base = screen.getByLabelText("Base URL")
    await userEvent.clear(base)
    await userEvent.type(base, "https://x.test/v1")
    await userEvent.type(screen.getByLabelText("API key"), "sk-bad")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    await waitFor(() => expect(refreshes()).toHaveLength(2))
    expect(apiRequests(http).some((r) => r.path === TEST_PATH)).toBe(false)
  })

  it("skips the test request when the saved base URL is blank", async () => {
    setup()
    http.route(BASE_PATH, { ...BASE_FIELD, value: null, source: "default" })
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.clear(screen.getByLabelText("Base URL"))
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]?.body).toEqual({ value: null })
    await waitFor(() => expect(refreshes()).toHaveLength(2))
    expect(apiRequests(http).some((r) => r.path === TEST_PATH)).toBe(false)
  })
})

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
    const post = apiRequests(http).find((r) => r.path === TEST_PATH)
    expect(post?.method).toBe("POST")
    expect(post?.body).toEqual({ base_url: "https://api.openai.com/v1", api_key: "sk-typed" })
  })

  it("omits a blank key", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    await screen.findByRole("status")
    expect(apiRequests(http).find((r) => r.path === TEST_PATH)?.body).toEqual({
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
    [
      {
        ...TEST_OK,
        outcome: "unreachable",
        model_count: null,
        status_code: null,
        message: "timed out",
      },
      "Unreachable: timed out",
    ],
    [
      {
        ...TEST_OK,
        outcome: "key_rejected",
        model_count: null,
        status_code: 401,
        message: "bad key",
      },
      "Key rejected (401): bad key",
    ],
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
    await waitFor(() =>
      expect(apiRequests(http).filter((r) => r.path === TEST_PATH)).toHaveLength(2),
    )
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull())
  })

  it("shows the test result from Save", async () => {
    setup()
    const failing: AgentConnectionTestResult = {
      ...TEST_OK,
      outcome: "key_rejected",
      model_count: null,
      status_code: 403,
      message: "nope",
    }
    http.route(KEY_PATH, KEY_FIELD)
    http.route(TEST_PATH, failing)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(await screen.findByRole("status")).toHaveTextContent("Key rejected (403): nope")
    expect(screen.getByRole("status")).toHaveClass("text-warning")
    expect(screen.getByLabelText("API key")).toHaveValue("")
  })

  it("shows the starred row's re-probed badge after a key save", async () => {
    setup()
    let saved = false
    http.route(KEY_PATH, () => {
      saved = true
      return KEY_FIELD
    })
    http.route(TEST_PATH, TEST_OK)
    http.route(MODELS_PATH, () =>
      saved
        ? withRow("openai/gpt-4o", { probe_status: "ok", probe_checked_at: minutesAgo(0) })
        : MODELS,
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
    const headers = screen
      .getAllByRole("button")
      .filter((b) => b.getAttribute("aria-expanded") !== null)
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
    await userEvent.click(
      await screen.findByRole("button", { name: "Make mistral-large the default" }),
    )

    await waitFor(() => expect(toasts().filter((t) => t.kind === "warning")).toHaveLength(1))
    const warning = toasts().find((t) => t.kind === "warning")
    expect(warning?.message).toContain("mistral-large")
    expect(warning?.message).toContain("model not found")
  })

  it("does not warn when starring a model that was not refused", async () => {
    setup()
    await userEvent.click(
      await screen.findByRole("button", { name: "Make mistral-large the default" }),
    )
    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(true))
    expect(toasts().filter((t) => t.kind === "warning")).toEqual([])
  })

  it("adds a typed model id the endpoint does not list, then clears the field", async () => {
    setup()
    await screen.findByText("gpt-4o")
    const field = screen.getByLabelText("Add model id")
    expect(field).toHaveAttribute("placeholder", "gpt-4o-mini")
    expect(
      screen.getByText("For a model the endpoint serves without listing it."),
    ).toBeInTheDocument()
    const add = screen.getByRole("button", { name: "Enable model" })
    expect(add).toBeDisabled()

    await userEvent.type(field, "  gpt-5.6-sol ")
    await userEvent.click(add)

    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(true))
    expect(apiRequests(http).find((r) => r.method === "PATCH")?.body).toEqual({
      id: "gpt-5.6-sol",
      enabled: true,
    })
    await waitFor(() => expect(field).toHaveValue(""))
  })

  it("adds on Enter and never from the search box", async () => {
    setup()
    await screen.findByText("gpt-4o")
    await userEvent.type(screen.getByLabelText("Search models"), "gpt-5.6-sol")
    expect(screen.queryByRole("button", { name: /^Enable gpt-5/ })).toBeNull()
    expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(false)

    await userEvent.type(screen.getByLabelText("Add model id"), "gpt-5.6-sol{Enter}")
    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(true))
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

    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(true))
    const patch = apiRequests(http).find((r) => r.method === "PATCH")
    expect(patch?.body).toEqual({ id: "openai/gpt-4o-mini", enabled: true })
  })

  it("sends default: true in the PATCH body when a star is clicked", async () => {
    setup()
    await screen.findByText("mistral-large")
    const star = screen.getByRole("button", { name: "Make mistral-large the default" })
    await userEvent.click(star)

    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(true))
    const patch = apiRequests(http).find((r) => r.method === "PATCH")
    expect(patch?.body).toEqual({ id: "mistral-large", default: true })
  })

  it("hides disabled rows behind the Enabled filter", async () => {
    setup()
    await screen.findByText("gpt-4o-mini")
    await userEvent.click(screen.getByRole("button", { name: "Enabled" }))
    expect(screen.queryByText("gpt-4o-mini")).toBeNull()
    expect(screen.getByText("gpt-4o")).toBeInTheDocument()
  })

  it("keeps a group open after the invalidation refetch reports its last enabled model disabled", async () => {
    setup()
    await screen.findByText("mistral-large")

    const headerFor = (text: string) =>
      screen
        .getAllByRole("button")
        .filter((b) => b.getAttribute("aria-expanded") !== null)
        .find((b) => b.textContent === text)
    expect(headerFor("1 enabled")).toHaveAttribute("aria-expanded", "true")

    // The PATCH's invalidation triggers a refetch, which this stubbed route
    // answers with the unlabelled group's only enabled model disabled.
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
