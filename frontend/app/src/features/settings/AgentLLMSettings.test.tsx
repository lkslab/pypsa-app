/**
 * The local-only assistant model card. What matters: it stays out of server
 * mode, it loads the saved config, and a save sends the edited fields (clearing
 * one as null) and refreshes the version query so the chat UI can appear.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { toast } from "sonner"
import { AuthProvider } from "@/stores/auth-provider"
import {
  recordInvalidations,
  stubFetch,
  testQueryClient,
  VERSION,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import SettingsPage from "./SettingsPage"
import { AgentLLMSettings } from "./AgentLLMSettings"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const PATH = "/api/v1/settings/agent-llm"

const settings = {
  models: ["gpt-4o", "gpt-4o-mini"],
  api_key: "sk-existing",
  base_url: "https://api.openai.com/v1",
  configured: true,
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

/** Render the card alone against a fresh client, exposing its invalidations. */
function renderCard() {
  http.route(PATH, settings)
  const client = testQueryClient()
  const invalidated = recordInvalidations(client)
  const Wrapper = wrapper(client)
  render(
    <Wrapper>
      <AgentLLMSettings />
    </Wrapper>,
  )
  return { invalidated }
}

const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

describe("AgentLLMSettings", () => {
  it("stays hidden in server mode", async () => {
    // auth_enabled off keeps the /auth/me probe from firing, so only version loads.
    http.route("/api/v1/version/", { ...VERSION, auth_enabled: false })
    const Wrapper = wrapper(testQueryClient(), ["/settings"])
    render(
      <Wrapper>
        <AuthProvider>
          <SettingsPage />
        </AuthProvider>
      </Wrapper>,
    )
    // About is the last card and always renders, so once it is here the page is settled.
    await screen.findByText("About")
    expect(screen.queryByText("Assistant model")).not.toBeInTheDocument()
  })

  it("renders the resolved values from the API", async () => {
    renderCard()
    // The inputs mount empty and fill once the query resolves, so wait for a value.
    await screen.findByDisplayValue("https://api.openai.com/v1")
    expect(screen.getByLabelText("Base URL")).toHaveValue("https://api.openai.com/v1")
    expect(screen.getByLabelText("API key")).toHaveValue("sk-existing")
    expect(screen.getByLabelText("Models")).toHaveValue("gpt-4o, gpt-4o-mini")
  })

  it("keeps Save disabled until a field changes", async () => {
    renderCard()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const save = screen.getByRole("button", { name: "Save" })
    expect(save).toBeDisabled()

    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    expect(save).toBeEnabled()
  })

  it("PUTs the edited fields and invalidates the version query", async () => {
    const { invalidated } = renderCard()
    await screen.findByDisplayValue("gpt-4o, gpt-4o-mini")
    const models = screen.getByLabelText("Models")
    await userEvent.clear(models)
    await userEvent.type(models, "llama3, mistral")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")
    expect(put?.path).toBe(PATH)
    expect(put?.body).toEqual({
      base_url: "https://api.openai.com/v1",
      api_key: "sk-existing",
      models: ["llama3", "mistral"],
    })
    // The version query carries the agent capability, so it must refresh too.
    await waitFor(() => expect(keys(invalidated)).toContain(`["version"]`))
    expect(keys(invalidated)).toContain(`["settings","agent-llm"]`)
  })

  it("announces a successful save with a toast", async () => {
    renderCard()
    await screen.findByDisplayValue("gpt-4o, gpt-4o-mini")
    const models = screen.getByLabelText("Models")
    await userEvent.clear(models)
    await userEvent.type(models, "llama3")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Assistant settings saved"))
  })

  it("shows a spinner in the Save button while the save is in flight", async () => {
    renderCard()
    await screen.findByDisplayValue("gpt-4o, gpt-4o-mini")
    const models = screen.getByLabelText("Models")
    await userEvent.clear(models)
    await userEvent.type(models, "llama3")

    // Hold the PUT open so the mutation stays pending and the button renders busy.
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})))
    const save = screen.getByRole("button", { name: "Save" })
    expect(save.querySelector(".animate-spin")).not.toBeInTheDocument()
    await userEvent.click(save)

    await waitFor(() => expect(save.querySelector(".animate-spin")).toBeInTheDocument())
  })

  it("sends null for a cleared field", async () => {
    renderCard()
    await screen.findByDisplayValue("sk-existing")
    const apiKey = screen.getByLabelText("API key")
    await userEvent.clear(apiKey)
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")
    expect(put?.body).toMatchObject({ api_key: null })
  })
})
