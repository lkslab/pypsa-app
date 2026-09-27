/**
 * Thumbs on a completed assistant turn: gated on deployment mode, an
 * optimistic `aria-pressed` before the PUT/DELETE settles, and the
 * thumbs-down popover collecting chips plus a comment before it rates.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { AuthContext, type AuthState } from "@/stores/auth"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { TurnFeedback } from "./TurnFeedback"

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unavailable",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

const FEEDBACK_PATH = "/api/v1/agent/sessions/s1/messages/m1/feedback"

function renderThumbs(
  rating: 1 | -1 | null | undefined = null,
  deploymentMode: AuthState["deploymentMode"] = "server",
) {
  return render(
    <AuthContext.Provider value={{ ...AUTH, deploymentMode }}>
      <TurnFeedback sessionId="s1" messageId="m1" rating={rating} />
    </AuthContext.Provider>,
    { wrapper: wrapper(testQueryClient()) },
  )
}

/**
 * A fetch stub whose response never resolves until the test calls `resolve`.
 * The plain harness stub answers synchronously enough that a mutation's
 * transient `isPending` window closes before a test can observe it - this
 * holds the request open so the optimistic render is the only thing to see.
 */
function deferredFetch() {
  const requests: { method: string; path: string; body: unknown }[] = []
  let resolveResponse: (value: Response) => void = () => {}
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request | string, init?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, init) : input
      const text = await request.clone().text()
      requests.push({
        method: request.method,
        path: new URL(request.url).pathname,
        body: text ? JSON.parse(text) : null,
      })
      return new Promise<Response>((resolve) => {
        resolveResponse = resolve
      })
    }),
  )
  return {
    requests,
    resolve: (body: unknown = {}, status = 200) =>
      resolveResponse(
        new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }),
      ),
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("TurnFeedback", () => {
  it("renders nothing in local mode", () => {
    stubFetch()
    renderThumbs(null, "local")

    expect(screen.queryByRole("button", { name: "Good answer" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Bad answer" })).not.toBeInTheDocument()
  })

  it("issues one PUT for thumbs up and shows the pressed state before the response resolves", async () => {
    const fetch = deferredFetch()
    renderThumbs()

    const up = screen.getByRole("button", { name: "Good answer" })
    fireEvent.click(up)

    await waitFor(() => expect(up).toHaveAttribute("aria-pressed", "true"))
    expect(fetch.requests).toHaveLength(1)
    expect(fetch.requests[0]).toMatchObject({
      method: "PUT",
      path: FEEDBACK_PATH,
      body: { rating: 1, tags: [], comment: null },
    })
    fetch.resolve()
  })

  it("opens the thumbs-down popover with chips, a comment box and the sharing note", async () => {
    stubFetch()
    const user = userEvent.setup()
    renderThumbs()

    await user.click(screen.getByRole("button", { name: "Bad answer" }))

    expect(screen.getByPlaceholderText("What went wrong? (optional)")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Not factual" })).toBeInTheDocument()
    expect(screen.getByText(/shares this conversation with the operator/i)).toBeInTheDocument()
  })

  it("thumbs down: selecting two chips and typing a comment PUTs rating -1 with both tags", async () => {
    const fetch = stubFetch()
    const user = userEvent.setup()
    renderThumbs()

    await user.click(screen.getByRole("button", { name: "Bad answer" }))
    await user.click(screen.getByRole("button", { name: "Not factual" }))
    await user.click(screen.getByRole("button", { name: "Too long" }))
    await user.type(screen.getByPlaceholderText("What went wrong? (optional)"), "wrong year")
    await user.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(fetch.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = fetch.requests.find((r) => r.method === "PUT")
    expect(put?.path).toBe(FEEDBACK_PATH)
    expect(put?.body).toEqual({ rating: -1, tags: ["not_factual", "too_long"], comment: "wrong year" })
  })

  it("clicking a filled thumb issues a DELETE and clears aria-pressed", async () => {
    const fetch = deferredFetch()
    renderThumbs(1)

    const up = screen.getByRole("button", { name: "Good answer" })
    expect(up).toHaveAttribute("aria-pressed", "true")

    fireEvent.click(up)

    await waitFor(() => expect(up).toHaveAttribute("aria-pressed", "false"))
    expect(fetch.requests).toHaveLength(1)
    expect(fetch.requests[0]).toMatchObject({ method: "DELETE", path: FEEDBACK_PATH })
    fetch.resolve()
  })

  it("clicking a filled thumbs-down clears it instead of reopening the popover", async () => {
    const fetch = stubFetch()
    const user = userEvent.setup()
    renderThumbs(-1)

    const down = screen.getByRole("button", { name: "Bad answer" })
    expect(down).toHaveAttribute("aria-pressed", "true")

    await user.click(down)

    expect(screen.queryByPlaceholderText("What went wrong? (optional)")).not.toBeInTheDocument()
    await waitFor(() => expect(fetch.requests.some((r) => r.method === "DELETE")).toBe(true))
  })
})
