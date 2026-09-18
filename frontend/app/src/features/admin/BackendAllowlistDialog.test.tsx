/**
 * The backend allowlist editor: an empty list reads as open to every member,
 * a populated one counts as "N users". Editing checks/unchecks users locally,
 * Clear resets in place without saving, and Save PUTs the whole set atomically.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { BackendResponse, UserResponse } from "@/lib/api/client"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { BackendAllowlistDialog } from "./BackendAllowlistDialog"
import { BackendsTab } from "./tabs/BackendsTab"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const backend = (id: string, allowlist: string[] = []): BackendResponse => ({
  id,
  name: `backend-${id}`,
  url: `http://backend-${id}`,
  is_active: true,
  allowlist_user_ids: allowlist,
  created_at: "2026-01-01T00:00:00Z",
})

const user = (id: string, username: string): UserResponse => ({
  id,
  username,
  email: `${username}@example.org`,
  role: "member",
  status: "active",
  permissions: [],
  created_at: "2026-01-01T00:00:00Z",
  last_login: null,
})

const ALICE = user("u1", "alice")
const BOB = user("u2", "bob")
const CAROL = user("u3", "carol")

describe("BackendsTab access column", () => {
  it("shows All members for an empty allowlist and N users for a populated one", async () => {
    http.route("/api/v1/admin/backends", [backend("b1", []), backend("b2", ["u1", "u2"])])
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <BackendsTab />
      </Wrapper>,
    )
    await screen.findByText("backend-b1")
    expect(screen.getByText("All members")).toBeInTheDocument()
    expect(screen.getByText("2 users")).toBeInTheDocument()
  })
})

describe("BackendAllowlistDialog", () => {
  const setup = (allowlist: string[] = []) => {
    http.route("/api/v1/admin/backends", [backend("b1", allowlist)])
    http.route("/api/v1/admin/users", {
      data: [ALICE, BOB, CAROL],
      meta: { count: 3, limit: 200, offset: 0, total: 3 },
    })
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <BackendAllowlistDialog backendId="b1" label="backend-b1" open onOpenChange={onOpenChange} />
      </Wrapper>,
    )
    return { onOpenChange }
  }

  const putBody = () =>
    http.requests.find((r) => r.method === "PUT" && r.path === "/api/v1/admin/backends/b1/allowlist")?.body as
      | { user_ids: string[] }
      | undefined

  it("pre-checks the allowlisted users", async () => {
    setup(["u1", "u2"])
    await screen.findByText("alice")
    expect(screen.getByRole("checkbox", { name: /alice/i })).toBeChecked()
    expect(screen.getByRole("checkbox", { name: /bob/i })).toBeChecked()
    expect(screen.getByRole("checkbox", { name: /carol/i })).not.toBeChecked()
  })

  it("checking a user and saving PUTs the new set", async () => {
    setup(["u1"])
    await screen.findByText("alice")
    await userEvent.click(screen.getByRole("checkbox", { name: /carol/i }))
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => {
      const body = putBody()
      expect(body?.user_ids).toBeDefined()
      expect(new Set(body?.user_ids)).toEqual(new Set(["u1", "u3"]))
    })
  })

  it("Clear then Save PUTs an empty list", async () => {
    const { onOpenChange } = setup(["u1", "u2"])
    await screen.findByText("alice")

    await userEvent.click(screen.getByRole("button", { name: "Clear" }))
    expect(screen.getByRole("checkbox", { name: /alice/i })).not.toBeChecked()
    expect(screen.getByRole("checkbox", { name: /bob/i })).not.toBeChecked()

    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(putBody()).toEqual({ user_ids: [] }))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("filters the user list by username or email", async () => {
    setup([])
    await screen.findByText("alice")

    await userEvent.type(screen.getByPlaceholderText(/search/i), "bob")
    expect(screen.queryByText("alice")).not.toBeInTheDocument()
    expect(screen.getByText("bob")).toBeInTheDocument()
  })

  it("filters the user list by an email-only substring", async () => {
    setup([])
    await screen.findByText("alice")

    await userEvent.type(screen.getByPlaceholderText(/search/i), "carol@")
    expect(screen.queryByText("alice")).not.toBeInTheDocument()
    expect(screen.queryByText("bob")).not.toBeInTheDocument()
    expect(screen.getByText("carol")).toBeInTheDocument()
  })
})
