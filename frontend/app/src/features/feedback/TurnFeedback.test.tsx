/**
 * Thumbs on a completed assistant turn: gated on deployment mode, an
 * optimistic `aria-pressed` before the PUT/DELETE settles, and the
 * thumbs-down popover collecting chips plus a comment before it rates.
 */
import type { ReactElement } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AgentMessageResponse, AgentSessionView } from "@/lib/api/types"
import { agentKeys } from "@/lib/api/queries"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { TurnFeedback } from "./TurnFeedback"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

/** Renders under the routed capabilities and waits for the thumbs when the inbox is on. */
const mount = async (ui: ReactElement, feedbackInbox: boolean) => {
  if (!http.hasRoute(FEEDBACK_PATH)) http.route(FEEDBACK_PATH, { message: "ok" }, 200)
  const view = renderApp(ui, {
    stub: http,
    auth: { version: { feedback_inbox: feedbackInbox } },
  })
  if (feedbackInbox) await screen.findByRole("button", { name: "Good answer" })
  return view
}

const FEEDBACK_PATH = "/api/v1/agent/sessions/s1/messages/m1/feedback"

function renderThumbs(rating: 1 | -1 | null | undefined = null, feedbackInbox = true) {
  return mount(<TurnFeedback sessionId="s1" messageId="m1" rating={rating} />, feedbackInbox)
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

/** The session view the rating patches: one settled row `m1` carrying the rating. */
function sessionView(rating: 1 | -1 | null): AgentSessionView {
  return {
    id: "s1",
    project_id: "p1",
    name: "Session",
    model: null,
    created_at: "2026-08-17T09:00:00Z",
    updated_at: "2026-08-17T09:00:00Z",
    seq: "0",
    cost: { amount: 0, currency: "EUR", unpriced: [] },
    monitors: [],
    messages: [agentMessage(rating)],
  }
}

/**
 * Reads the cached session view the same way a real caller (ChatPane) does,
 * so the optimistic write a click performs (`onMutate` in queries/feedback.ts)
 * is what drives the pressed state here rather than a fabricated pending flag.
 * `initialData` seeds the query at the moment this observer mounts (rather
 * than before, via `setQueryData` on a still-observer-less query), so the
 * harness's `gcTime: 0` client never gets a window to reap the row before
 * anything is watching it; the mutation's own `setQueryData` then reaches
 * this same observer, and `staleTime: Infinity` keeps it from being
 * clobbered by a refetch on mount.
 */
function Harness({ initialRating }: { initialRating: 1 | -1 | null }) {
  const qc = useQueryClient()
  const { data } = useQuery({
    queryKey: agentKeys.session("s1"),
    // onSettled invalidates this key, which refetches on this mounted
    // observer; a fake GET must echo the cache back rather than the fixed
    // seed, or it would stomp the mutation's own optimistic write.
    queryFn: () =>
      qc.getQueryData<AgentSessionView>(agentKeys.session("s1")) ?? sessionView(initialRating),
    initialData: sessionView(initialRating),
    staleTime: Number.POSITIVE_INFINITY,
  })
  const rating = data.messages?.find((m) => m.id === "m1")?.rating ?? null
  return <TurnFeedback sessionId="s1" messageId="m1" rating={rating} />
}

function renderThumbsWithCache(initialRating: 1 | -1 | null) {
  return mount(<Harness initialRating={initialRating} />, true)
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("TurnFeedback", () => {
  it("renders nothing without a feedback inbox", async () => {
    await renderThumbs(null, false)

    // The inbox flag comes from the resolved version, so the thumbs drop out once it lands.
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Good answer" })).not.toBeInTheDocument(),
    )
    expect(screen.queryByRole("button", { name: "Bad answer" })).not.toBeInTheDocument()
  })

  it("issues one PUT for thumbs up and the optimistic cache write shows the pressed state", async () => {
    await renderThumbsWithCache(null)

    const up = screen.getByRole("button", { name: "Good answer" })
    expect(up).toHaveAttribute("aria-pressed", "false")
    fireEvent.click(up)

    await waitFor(() => expect(up).toHaveAttribute("aria-pressed", "true"))
    expect(apiRequests(http)).toHaveLength(1)
    expect(apiRequests(http)[0]).toMatchObject({
      method: "PUT",
      path: FEEDBACK_PATH,
      body: { rating: 1, tags: [], comment: null },
    })
  })

  it("rolls the optimistic rating back on the view's row when the PUT fails", async () => {
    // Held until the pressed state is seen, or a same-tick answer would roll the thumb back unobserved.
    let fail!: () => void
    const held = new Promise<{ detail: string }>((resolve) => {
      fail = () => resolve({ detail: "nope" })
    })
    http.route(FEEDBACK_PATH, () => held, 500)
    await renderThumbsWithCache(null)

    const up = screen.getByRole("button", { name: "Good answer" })
    fireEvent.click(up)

    await waitFor(() => expect(up).toHaveAttribute("aria-pressed", "true"))
    fail()
    await waitFor(() => expect(up).toHaveAttribute("aria-pressed", "false"))
    expect(apiRequests(http).filter((r) => r.method === "PUT")).toHaveLength(1)
  })

  it("opens the thumbs-down popover with chips, a comment box and the sharing note", async () => {
    const user = userEvent.setup()
    await renderThumbs()

    await user.click(screen.getByRole("button", { name: "Bad answer" }))

    expect(screen.getByRole("group", { name: "What went wrong?" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Not factual" })).toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: "Comment (optional)" })).toBeInTheDocument()
    expect(screen.getByText(/shares this chat with the operator/i)).toBeInTheDocument()
  })

  it("thumbs down: selecting two chips and typing a comment PUTs rating -1 with both tags", async () => {
    const user = userEvent.setup()
    await renderThumbs()

    await user.click(screen.getByRole("button", { name: "Bad answer" }))
    await user.click(screen.getByRole("button", { name: "Not factual" }))
    await user.click(screen.getByRole("button", { name: "Too long" }))
    await user.type(screen.getByRole("textbox", { name: "Comment (optional)" }), "wrong year")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PUT")).toBe(true))
    const put = apiRequests(http).find((r) => r.method === "PUT")
    expect(put?.path).toBe(FEEDBACK_PATH)
    expect(put?.body).toEqual({
      rating: -1,
      tags: ["not_factual", "too_long"],
      comment: "wrong year",
    })
  })

  it("clicking a filled thumb issues a DELETE and the optimistic cache write clears aria-pressed", async () => {
    await renderThumbsWithCache(1)

    const up = screen.getByRole("button", { name: "Good answer" })
    expect(up).toHaveAttribute("aria-pressed", "true")

    fireEvent.click(up)

    await waitFor(() => expect(up).toHaveAttribute("aria-pressed", "false"))
    expect(apiRequests(http)).toHaveLength(1)
    expect(apiRequests(http)[0]).toMatchObject({ method: "DELETE", path: FEEDBACK_PATH })
  })

  it("clicking a filled thumbs-down clears it instead of reopening the popover", async () => {
    const user = userEvent.setup()
    await renderThumbs(-1)

    const down = screen.getByRole("button", { name: "Bad answer" })
    expect(down).toHaveAttribute("aria-pressed", "true")

    await user.click(down)

    expect(screen.queryByRole("group", { name: "What went wrong?" })).not.toBeInTheDocument()
    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "DELETE")).toBe(true))
  })
})
