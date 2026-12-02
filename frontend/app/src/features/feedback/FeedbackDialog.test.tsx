/**
 * The Send-feedback dialog: gated Send button (server mode only), the GitHub
 * fallback available in both modes, and the context the dialog assembles
 * itself (route, app version, mode, user agent, active session).
 */
import { fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useTabStore } from "@/workspace"
import { useActiveSessions } from "@/features/assistant"
import {
  apiRequests,
  renderApp,
  stubClipboard,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { FeedbackDialog } from "./FeedbackDialog"

let http: FetchStub

const SLOW_FIND = { timeout: 5_000 }

// Pastes in one event, since a timed-out test's leftover keystrokes typed into the next test's field.
async function comment(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.click(screen.getByRole("textbox"))
  await user.paste(text)
}

function renderDialog(feedbackInbox = true, path = "/projects/p1") {
  http.route("/api/v1/feedback", { id: "f1" }, 200)
  return renderApp(<FeedbackDialog request={{ kind: "feedback" }} onOpenChange={() => {}} />, {
    stub: http,
    route: path,
    auth: {
      version: {
        version: "2026.9.0",
        pypsa_version: "0.35",
        feedback_inbox: feedbackInbox,
      },
    },
  })
}

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  vi.unstubAllGlobals()
  useTabStore.setState({ activeProjectId: null })
  useActiveSessions.setState({ activeSessions: {} })
})

// The dialog mounts the whole app harness, which can take seconds on a loaded runner.
describe("FeedbackDialog", { timeout: 15_000 }, () => {
  it("no inbox: no Send button; the primary opens a github.com issues URL", async () => {
    const openSpy = vi.fn()
    vi.stubGlobal("open", openSpy)
    const user = userEvent.setup()
    renderDialog(false)

    // The dialog reads the inbox flag from the resolved version, so Send drops out once it lands.
    await waitFor(
      () => expect(screen.queryByRole("button", { name: "Send feedback" })).not.toBeInTheDocument(),
      SLOW_FIND,
    )
    const githubButton = screen.getByRole("button", { name: "Open GitHub issue" })
    expect(githubButton).toBeInTheDocument()

    await comment(user, "Something is broken")
    await user.click(githubButton)

    expect(openSpy).toHaveBeenCalledTimes(1)
    const [url] = openSpy.mock.calls[0] as [string, string, string]
    expect(url).toMatch(/^https:\/\/github\.com\/lkslab\/pypsa-app\/issues\/new/)
  })

  it("previews an unknown mode, not a server, while /version is pending", async () => {
    http.route("/api/v1/version/", () => new Promise(() => {}), 200)
    renderApp(<FeedbackDialog request={{ kind: "feedback" }} onOpenChange={() => {}} />, {
      stub: http,
    })

    fireEvent.click(await screen.findByRole("button", { name: /Preview/ }, SLOW_FIND))
    expect(await screen.findByText(/Mode unknown/)).toBeInTheDocument()
  })

  it("inbox: Send POSTs /api/v1/feedback with kind, comment and context", async () => {
    const user = userEvent.setup()
    renderDialog(true, "/projects/p1/networks/n1")

    await comment(user, "It crashed on load")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await vi.waitFor(
      () => expect(apiRequests(http).some((r) => r.method === "POST")).toBe(true),
      SLOW_FIND,
    )
    const post = apiRequests(http).find((r) => r.method === "POST")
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
    http.route("/api/v1/agent/sessions/", [
      {
        id: "session-1234-5678",
        name: "Chat",
        model: null,
        project_id: "p1",
        updated_at: "2025-01-01T00:00:00Z",
      },
    ])
    const user = userEvent.setup()
    renderDialog(true, "/projects/p1/networks/n1")

    await comment(user, "Session-scoped report")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await vi.waitFor(
      () => expect(apiRequests(http).some((r) => r.method === "POST")).toBe(true),
      SLOW_FIND,
    )
    const post = apiRequests(http).find((r) => r.method === "POST")
    expect(post?.body).toMatchObject({ context: { session_id: "session-1234-5678" } })
  })

  it("with a remembered session but no active project, the POST context omits session_id", async () => {
    useTabStore.setState({ activeProjectId: null })
    useActiveSessions.setState({ activeSessions: { p1: "session-1234-5678" } })
    const user = userEvent.setup()
    renderDialog(true, "/projects")

    await comment(user, "Off-project report")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await vi.waitFor(
      () => expect(apiRequests(http).some((r) => r.method === "POST")).toBe(true),
      SLOW_FIND,
    )
    const post = apiRequests(http).find((r) => r.method === "POST")
    const context = (post?.body as { context?: Record<string, unknown> } | undefined)?.context
    expect(context).not.toHaveProperty("session_id")
  })

  it("unticking the details box sends only version and mode", async () => {
    useTabStore.setState({ activeProjectId: "p1" })
    useActiveSessions.setState({ activeSessions: { p1: "session-1234-5678" } })
    http.route("/api/v1/agent/sessions/", [
      {
        id: "session-1234-5678",
        name: "Chat",
        model: null,
        project_id: "p1",
        updated_at: "2025-01-01T00:00:00Z",
      },
    ])
    const user = userEvent.setup()
    renderDialog(true, "/projects/p1/networks/n1")

    await user.click(screen.getByRole("checkbox", { name: "Include page and browser details" }))
    await comment(user, "Private report")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await vi.waitFor(
      () => expect(apiRequests(http).some((r) => r.method === "POST")).toBe(true),
      SLOW_FIND,
    )
    const post = apiRequests(http).find((r) => r.method === "POST")
    const context = (post?.body as { context?: Record<string, unknown> } | undefined)?.context
    expect(context).toEqual({ route: "", app_version: "2026.9.0", mode: "server", user_agent: "" })
  })

  it("a 9000-character comment routes through the clipboard and opens the bare template URL", async () => {
    const openSpy = vi.fn()
    vi.stubGlobal("open", openSpy)
    renderDialog()
    const { writeText } = stubClipboard()

    const textarea = screen.getByRole("textbox")
    fireEvent.change(textarea, { target: { value: "x".repeat(9000) } })
    fireEvent.click(await screen.findByRole("button", { name: "GitHub issue instead" }, SLOW_FIND))

    await vi.waitFor(() => expect(writeText).toHaveBeenCalledTimes(1), SLOW_FIND)
    expect(openSpy).toHaveBeenCalledTimes(1)
    const [url] = openSpy.mock.calls[0] as [string, string, string]
    expect(url).toBe("https://github.com/lkslab/pypsa-app/issues/new?template=bug.yml")
  })
})
