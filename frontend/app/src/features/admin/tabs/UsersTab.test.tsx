/** Status drives which lifecycle action a row offers, pending gets Approve/Reject, active gets Disable, disabled gets Enable, and each must hit its matching endpoint. */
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

const user = (status: "pending" | "active" | "disabled", role: "admin" | "member" = "member") => ({
  id: "u1",
  username: "maggie",
  email: "maggie@example.org",
  role,
  status,
  permissions: [],
  created_at: "2026-01-01T00:00:00Z",
  last_login: null,
})

const setup = (status: "pending" | "active" | "disabled", role: "admin" | "member" = "member") => {
  http.route("/api/v1/admin/users", {
    data: [user(status, role)],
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
const patched = (path: string) => http.requests.find((r) => r.method === "PATCH" && r.path === path)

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

  it("shows the role as a badge, not an inline control", async () => {
    setup("active", "member")
    await screen.findByText("maggie")
    expect(screen.getByText("Member")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^admin$/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^member$/i })).not.toBeInTheDocument()
  })

  it("promotes a member to admin from the row menu", async () => {
    setup("active", "member")
    await openMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: /make admin/i }))
    const request = patched("/api/v1/admin/users/u1/role")
    expect(request).toBeDefined()
    expect(request?.body).toEqual({ role: "admin" })
  })

  it("offers to demote an admin back to member from the row menu", async () => {
    setup("active", "admin")
    await openMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: /make member/i }))
    const request = patched("/api/v1/admin/users/u1/role")
    expect(request).toBeDefined()
    expect(request?.body).toEqual({ role: "member" })
  })
})
