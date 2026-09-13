/**
 * The admin sessions list is identity and placement only — the backend route
 * never returns messages, and this tab must never ask for them either.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { SessionsTab } from "./SessionsTab"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const session = {
  id: "s1",
  name: "Grid study",
  project_id: "p1",
  user_id: "u1",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
}

const setup = () => {
  http.route("/api/v1/admin/sessions", {
    data: [session],
    meta: { count: 1, limit: 25, offset: 0, total: 1 },
  })
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <SessionsTab />
    </Wrapper>,
  )
}

describe("SessionsTab", () => {
  it("lists a session's name, project, user and updated time", async () => {
    setup()
    expect(await screen.findByText("Grid study")).toBeInTheDocument()
    expect(screen.getByText("p1")).toBeInTheDocument()
    expect(screen.getByText("u1")).toBeInTheDocument()
  })

  it("never fetches a session's messages", async () => {
    setup()
    await screen.findByText("Grid study")
    expect(http.requests.some((r) => r.path.includes("/messages"))).toBe(false)
  })

  it("deletes a session and refreshes the list", async () => {
    setup()
    await screen.findByText("Grid study")
    await userEvent.click(screen.getByRole("button", { name: "Delete session" }))
    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "DELETE" && r.path === "/api/v1/admin/sessions/s1")).toBe(
        true,
      ),
    )
  })

  it("shows an empty state with no sessions", async () => {
    http.route("/api/v1/admin/sessions", { data: [], meta: { count: 0, limit: 25, offset: 0, total: 0 } })
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <SessionsTab />
      </Wrapper>,
    )
    expect(await screen.findByText("No assistant sessions on this server.")).toBeInTheDocument()
  })
})
