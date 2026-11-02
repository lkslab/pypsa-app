/**
 * The Send-feedback dialog: gated Send button (server mode only), the GitHub
 * fallback available in both modes, and the context the dialog assembles
 * itself (route, app version, mode, user agent, active session).
 */
import { fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useTabStore } from "@/workspace"
import { useActiveSessions } from "@/features/assistant"
import { stubClipboard, stubFetch, testQueryClient, VERSION, wrapper } from "@/test/query-harness"
import { FeedbackDialog } from "./FeedbackDialog"

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: { ...VERSION, version: "2026.9.0", pypsa_version: "0.35" },
  runsEnabled: true,
  agent: "unconfigured",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  canConfigureModels: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

function renderDialog(deploymentMode: AuthState["deploymentMode"] = "server", path = "/projects/p1") {
  return render(
    <AuthContext.Provider value={{ ...AUTH, deploymentMode }}>
      <FeedbackDialog open onOpenChange={() => {}} />
    </AuthContext.Provider>,
    { wrapper: wrapper(testQueryClient(), [path]) },
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
  useTabStore.setState({ activeProjectId: null })
  useActiveSessions.setState({ activeSessions: {} })
})

describe("FeedbackDialog", () => {
  it("local mode: no Send button; the primary opens a github.com issues URL", async () => {
    stubFetch()
    const openSpy = vi.fn()
    vi.stubGlobal("open", openSpy)
    const user = userEvent.setup()
    renderDialog("local")

    expect(screen.queryByRole("button", { name: "Send feedback" })).not.toBeInTheDocument()
    const githubButton = screen.getByRole("button", { name: "Open GitHub issue" })
    expect(githubButton).toBeInTheDocument()

    await user.type(screen.getByRole("textbox"), "Something is broken")
    await user.click(githubButton)

    expect(openSpy).toHaveBeenCalledTimes(1)
    const [url] = openSpy.mock.calls[0] as [string, string, string]
    expect(url).toMatch(/^https:\/\/github\.com\/lkslab\/pypsa-app\/issues\/new/)
  })

  it("server mode: Send POSTs /api/v1/feedback with kind, comment and context", async () => {
    const fetch = stubFetch()
    const user = userEvent.setup()
    renderDialog("server", "/projects/p1/networks/n1")

    await user.type(screen.getByRole("textbox"), "It crashed on load")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await vi.waitFor(() => expect(fetch.requests.some((r) => r.method === "POST")).toBe(true))
    const post = fetch.requests.find((r) => r.method === "POST")
    expect(post?.path).toBe("/api/v1/feedback")
    expect(post?.body).toMatchObject({
      kind: "bug",
      comment: "It crashed on load",
      context: {
        route: "/projects/p1/networks/n1",
        app_version: "2026.9.0",
        mode: "server",
        user_agent: expect.any(String),
      },
    })
  })

  it("with an active project and a remembered session, the POST context carries session_id", async () => {
    useTabStore.setState({ activeProjectId: "p1" })
    useActiveSessions.setState({ activeSessions: { p1: "session-1234-5678" } })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/", [{ id: "session-1234-5678", name: "Chat", model: null, project_id: "p1", updated_at: "2025-01-01T00:00:00Z" }])
    const user = userEvent.setup()
    renderDialog("server", "/projects/p1/networks/n1")

    await user.type(screen.getByRole("textbox"), "Session-scoped report")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await vi.waitFor(() => expect(fetch.requests.some((r) => r.method === "POST")).toBe(true))
    const post = fetch.requests.find((r) => r.method === "POST")
    expect(post?.body).toMatchObject({ context: { session_id: "session-1234-5678" } })
  })

  it("with a remembered session but no active project, the POST context omits session_id", async () => {
    useTabStore.setState({ activeProjectId: null })
    useActiveSessions.setState({ activeSessions: { p1: "session-1234-5678" } })
    const fetch = stubFetch()
    const user = userEvent.setup()
    renderDialog("server", "/settings")

    await user.type(screen.getByRole("textbox"), "Off-project report")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await vi.waitFor(() => expect(fetch.requests.some((r) => r.method === "POST")).toBe(true))
    const post = fetch.requests.find((r) => r.method === "POST")
    const context = (post?.body as { context?: Record<string, unknown> } | undefined)?.context
    expect(context).not.toHaveProperty("session_id")
  })

  it("unticking the details box sends only version and mode", async () => {
    useTabStore.setState({ activeProjectId: "p1" })
    useActiveSessions.setState({ activeSessions: { p1: "session-1234-5678" } })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/", [{ id: "session-1234-5678", name: "Chat", model: null, project_id: "p1", updated_at: "2025-01-01T00:00:00Z" }])
    const user = userEvent.setup()
    renderDialog("server", "/projects/p1/networks/n1")

    await user.click(screen.getByRole("checkbox", { name: "Include page and browser details" }))
    await user.type(screen.getByRole("textbox"), "Private report")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await vi.waitFor(() => expect(fetch.requests.some((r) => r.method === "POST")).toBe(true))
    const post = fetch.requests.find((r) => r.method === "POST")
    const context = (post?.body as { context?: Record<string, unknown> } | undefined)?.context
    expect(context).toEqual({ route: "", app_version: "2026.9.0", mode: "server", user_agent: "" })
  })

  it("a 9000-character comment routes through the clipboard and opens the bare template URL", async () => {
    stubFetch()
    const openSpy = vi.fn()
    vi.stubGlobal("open", openSpy)
    renderDialog("server")
    const { writeText } = stubClipboard()

    const textarea = screen.getByRole("textbox")
    fireEvent.change(textarea, { target: { value: "x".repeat(9000) } })
    fireEvent.click(screen.getByRole("button", { name: "GitHub issue instead" }))

    await vi.waitFor(() => expect(writeText).toHaveBeenCalledTimes(1))
    expect(openSpy).toHaveBeenCalledTimes(1)
    const [url] = openSpy.mock.calls[0] as [string, string, string]
    expect(url).toBe("https://github.com/lkslab/pypsa-app/issues/new?template=bug.yml")
  })
})
