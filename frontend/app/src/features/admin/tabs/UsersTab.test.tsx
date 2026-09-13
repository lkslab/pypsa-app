/**
 * The status column drives which lifecycle action a row's menu offers: a
 * pending signup gets Approve/Reject, an active account gets Disable, a
 * disabled one gets Enable. Each has to land on the matching endpoint rather
 * than a stale "deactivate always disables" branch.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { UsersTab } from "./UsersTab"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const user = (status: "pending" | "active" | "disabled") => ({
  id: "u1",
  username: "maggie",
  email: "maggie@example.org",
  role: "member" as const,
  status,
  permissions: [],
  created_at: "2026-01-01T00:00:00Z",
  last_login: null,
})

const setup = (status: "pending" | "active" | "disabled") => {
  http.route("/api/v1/admin/users", {
    data: [user(status)],
    meta: { count: 1, limit: 200, offset: 0, total: 1 },
  })
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <UsersTab />
    </Wrapper>,
  )
}

const openMenu = async () => {
  await screen.findByText("maggie")
  await userEvent.click(screen.getByRole("button", { name: "User actions" }))
}

const posted = (path: string) => http.requests.find((r) => r.method === "POST" && r.path === path)

describe("UsersTab", () => {
  it("approves a pending user", async () => {
    setup("pending")
    await openMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: /approve/i }))
    await waitFor(() => expect(posted("/api/v1/admin/users/u1/approve")).toBeDefined())
  })

  it("rejects a pending user through the disable route", async () => {
    setup("pending")
    await openMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: /reject/i }))
    await waitFor(() => expect(posted("/api/v1/admin/users/u1/disable")).toBeDefined())
  })

  it("offers only Disable, not Approve or Enable, for an active user", async () => {
    setup("active")
    await openMenu()
    const disable = await screen.findByRole("menuitem", { name: /disable/i })
    expect(screen.queryByRole("menuitem", { name: /approve/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /enable/i })).not.toBeInTheDocument()
    await userEvent.click(disable)
    await waitFor(() => expect(posted("/api/v1/admin/users/u1/disable")).toBeDefined())
  })

  it("offers only Enable, not Approve or Disable, for a disabled user", async () => {
    setup("disabled")
    await openMenu()
    const enable = await screen.findByRole("menuitem", { name: /enable/i })
    expect(screen.queryByRole("menuitem", { name: /approve/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /disable/i })).not.toBeInTheDocument()
    await userEvent.click(enable)
    await waitFor(() => expect(posted("/api/v1/admin/users/u1/enable")).toBeDefined())
  })

  it("shows the status badge", async () => {
    setup("disabled")
    await screen.findByText("maggie")
    expect(screen.getByText("Disabled")).toBeInTheDocument()
  })
})
