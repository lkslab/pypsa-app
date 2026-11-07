/** The admin feedback list: ratings and reports side by side, a row opens the
 * conversation snapshot (ratings) or the report's context (everything else). */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import type { FeedbackAdminResponse } from "@/lib/api/types"
import { FeedbackTab } from "./FeedbackTab"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const rating: FeedbackAdminResponse = {
  id: "f1",
  user_id: "u1",
  username: "alice",
  kind: "rating" as const,
  message_id: "m1",
  rating: -1,
  tags: ["not_factual"],
  comment: "Wrong numbers",
  context: {},
  snapshot: {
    version: 1,
    model: "gpt-test",
    messages: [
      {
        role: "user",
        status: "complete",
        parts: { version: 1, parts: [{ type: "text", text: "What is the capacity?" }] },
      },
      {
        role: "assistant",
        status: "complete",
        parts: { version: 1, parts: [{ type: "text", text: "The capacity is 42 MW." }] },
      },
    ],
  },
  created_at: "2026-01-01T00:00:00Z",
}

const partlessRating: FeedbackAdminResponse = {
  id: "f3",
  user_id: "u3",
  username: "carol",
  kind: "rating" as const,
  message_id: "m3",
  rating: 1,
  tags: [],
  comment: "Interrupted turn",
  context: {},
  snapshot: {
    version: 1,
    model: "gpt-test",
    messages: [
      {
        role: "user",
        status: "complete",
        parts: { version: 1, parts: [{ type: "text", text: "Hi" }] },
      },
      { role: "assistant", status: "interrupted", parts: {} },
    ],
  },
  created_at: "2026-01-03T00:00:00Z",
}

const bugReport: FeedbackAdminResponse = {
  id: "f2",
  user_id: "u2",
  username: "bob",
  kind: "bug" as const,
  message_id: null,
  rating: null,
  tags: [],
  comment: "The map is blank",
  context: { route: "/projects/p1", app_version: "1.0.0", mode: "server", user_agent: "Chrome" },
  snapshot: null,
  created_at: "2026-01-02T00:00:00Z",
}

const setup = (data: FeedbackAdminResponse[] = [rating, bugReport]) => {
  http.route("/api/v1/admin/feedback", {
    data,
    meta: { count: data.length, limit: 25, offset: 0, total: data.length },
  })
  renderApp(<FeedbackTab />, { stub: http })
}

describe("FeedbackTab", () => {
  it("renders one row per item with kind, username and comment", async () => {
    setup()
    expect(await screen.findByText("alice")).toBeInTheDocument()
    expect(screen.getByText("bob")).toBeInTheDocument()
    expect(screen.getByText("Wrong numbers")).toBeInTheDocument()
    expect(screen.getByText("The map is blank")).toBeInTheDocument()
    // `Rating` also names the Rating column header, so the row's Type badge
    // is one of at least two matches. `Bug` has no such column.
    expect(screen.getAllByText("Rating").length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText("Bug")).toBeInTheDocument()
  })

  it("sends a filter_q naming kind when the bug facet is selected", async () => {
    // Only the rating row, so the `Bug` facet option is the sole match for its text.
    setup([rating])
    await screen.findByText("alice")
    await userEvent.click(screen.getByRole("button", { name: /kind/i }))
    await userEvent.click(await screen.findByText("Bug"))

    await waitFor(() => {
      const last = apiRequests(http)
        .filter((r) => r.path === "/api/v1/admin/feedback")
        .at(-1)
      expect(last).toBeDefined()
      const filterQ = new URL(last!.url).searchParams.get("filter_q")
      expect(filterQ).toBeTruthy()
      const parsed = JSON.parse(filterQ!)
      expect(JSON.stringify(parsed)).toContain('"kind"')
      expect(JSON.stringify(parsed)).toContain("bug")
    })
  })

  it("opens the snapshot sheet on a rating row, showing the assistant's text", async () => {
    setup()
    await userEvent.click(await screen.findByText("Wrong numbers"))
    expect(await screen.findByText("The capacity is 42 MW.")).toBeInTheDocument()
  })

  it("opens the sheet on a non-rating row, showing kind, comment and context", async () => {
    setup()
    await userEvent.click(await screen.findByText("The map is blank"))
    expect(await screen.findAllByText("The map is blank")).not.toHaveLength(0)
    expect(screen.getByText(/\/projects\/p1/)).toBeInTheDocument()
  })

  it("opens the sheet on a rating row whose message has no parts array, without crashing", async () => {
    setup([partlessRating])
    await userEvent.click(await screen.findByText("Interrupted turn"))
    expect(await screen.findByText("Hi")).toBeInTheDocument()
  })

  it("offers to clear filters when q matches nothing", async () => {
    http.route("/api/v1/admin/feedback", {
      data: [],
      meta: { count: 0, limit: 25, offset: 0, total: 0 },
    })
    renderApp(<FeedbackTab />, { stub: http, route: "/?q=zzz" })
    expect(await screen.findByText("No feedback matches this filter.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeInTheDocument()
  })
})
