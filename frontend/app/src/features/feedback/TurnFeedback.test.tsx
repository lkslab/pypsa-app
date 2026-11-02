/**
 * Thumbs on a completed assistant turn: gated on deployment mode, an
 * optimistic `aria-pressed` before the PUT/DELETE settles, and the
 * thumbs-down popover collecting chips plus a comment before it rates.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { AgentMessageResponse } from "@/lib/api/client"
import { keys } from "@/lib/api/queries"
import { AuthContext, type AuthState } from "@/stores/auth"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { TurnFeedback } from "./TurnFeedback"

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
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

function agentMessage(rating: 1 | -1 | null): AgentMessageResponse {
  return {
    id: "m1",
    role: "assistant",
    parts: { version: 1, parts: [] },
    parts_seq: "0",
    active: true,
    status: "complete",
    created_at: "2026-08-17T09:00:00Z",
    rating,
  }
}

/**
 * Reads the cached message list the same way a real caller (ChatMessage) does,
 * so the optimistic write a click performs (`onMutate` in queries/feedback.ts)
 * is what drives the pressed state here rather than a fabricated pending flag.
 * `initialData` seeds the query at the moment this observer mounts (rather
 * than before, via `setQueryData` on a still-observer-less query), so the
 * harness's `gcTime: 0` client never gets a window to reap the row before
 * anything is watching it; the mutation's own `setQueryData` then reaches
 * this same observer, and `staleTime: Infinity` keeps it from being
 * clobbered by a refetch on mount.
 */
function Harness({
  initialRating,
  deploymentMode,
}: {
  initialRating: 1 | -1 | null
  deploymentMode: AuthState["deploymentMode"]
}) {
  const qc = useQueryClient()
  const { data } = useQuery({
    queryKey: keys.agentMessages("s1"),
    // onSettled invalidates this key, which refetches on this mounted
    // observer; a fake GET must echo the cache back rather than the fixed
    // seed, or it would stomp the mutation's own optimistic write.
    queryFn: () =>
      qc.getQueryData<AgentMessageResponse[]>(keys.agentMessages("s1")) ?? [
        agentMessage(initialRating),
      ],
    initialData: [agentMessage(initialRating)],
    staleTime: Number.POSITIVE_INFINITY,
  })
  const rating = data.find((m) => m.id === "m1")?.rating ?? null
  return (
    <AuthContext.Provider value={{ ...AUTH, deploymentMode }}>
      <TurnFeedback sessionId="s1" messageId="m1" rating={rating} />
    </AuthContext.Provider>
  )
}

function renderThumbsWithCache(
  initialRating: 1 | -1 | null,
  deploymentMode: AuthState["deploymentMode"] = "server",
) {
  return render(<Harness initialRating={initialRating} deploymentMode={deploymentMode} />, {
    wrapper: wrapper(testQueryClient()),
  })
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

  it("issues one PUT for thumbs up and the optimistic cache write shows the pressed state", async () => {
    const fetch = stubFetch()
    renderThumbsWithCache(null)

    const up = screen.getByRole("button", { name: "Good answer" })
    expect(up).toHaveAttribute("aria-pressed", "false")
    fireEvent.click(up)

    await waitFor(() => expect(up).toHaveAttribute("aria-pressed", "true"))
    expect(fetch.requests).toHaveLength(1)
    expect(fetch.requests[0]).toMatchObject({
      method: "PUT",
      path: FEEDBACK_PATH,
      body: { rating: 1, tags: [], comment: null },
    })
  })

  it("opens the thumbs-down popover with chips, a comment box and the sharing note", async () => {
    stubFetch()
    const user = userEvent.setup()
    renderThumbs()

    await user.click(screen.getByRole("button", { name: "Bad answer" }))

    expect(screen.getByRole("group", { name: "What went wrong?" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Not factual" })).toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: "Comment (optional)" })).toBeInTheDocument()
    expect(screen.getByText(/shares this chat with the operator/i)).toBeInTheDocument()
  })

  it("thumbs down: selecting two chips and typing a comment PUTs rating -1 with both tags", async () => {
    const fetch = stubFetch()
    const user = userEvent.setup()
    renderThumbs()

    await user.click(screen.getByRole("button", { name: "Bad answer" }))
    await user.click(screen.getByRole("button", { name: "Not factual" }))
    await user.click(screen.getByRole("button", { name: "Too long" }))
    await user.type(screen.getByRole("textbox", { name: "Comment (optional)" }), "wrong year")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await waitFor(() => expect(fetch.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = fetch.requests.find((r) => r.method === "PUT")
    expect(put?.path).toBe(FEEDBACK_PATH)
    expect(put?.body).toEqual({ rating: -1, tags: ["not_factual", "too_long"], comment: "wrong year" })
  })

  it("clicking a filled thumb issues a DELETE and the optimistic cache write clears aria-pressed", async () => {
    const fetch = stubFetch()
    renderThumbsWithCache(1)

    const up = screen.getByRole("button", { name: "Good answer" })
    expect(up).toHaveAttribute("aria-pressed", "true")

    fireEvent.click(up)

    await waitFor(() => expect(up).toHaveAttribute("aria-pressed", "false"))
    expect(fetch.requests).toHaveLength(1)
    expect(fetch.requests[0]).toMatchObject({ method: "DELETE", path: FEEDBACK_PATH })
  })

  it("clicking a filled thumbs-down clears it instead of reopening the popover", async () => {
    const fetch = stubFetch()
    const user = userEvent.setup()
    renderThumbs(-1)

    const down = screen.getByRole("button", { name: "Bad answer" })
    expect(down).toHaveAttribute("aria-pressed", "true")

    await user.click(down)

    expect(screen.queryByRole("group", { name: "What went wrong?" })).not.toBeInTheDocument()
    await waitFor(() => expect(fetch.requests.some((r) => r.method === "DELETE")).toBe(true))
  })
})
