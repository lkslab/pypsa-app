/**
 * Deleting a user cascades to everything they own (every owner FK is ON DELETE
 * CASCADE, and the route is a bare db.delete). The confirm has to say that, so
 * these tests pin the blast-radius wording and the type-to-confirm gate.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { DeleteServiceAccountConfirm, DeleteUserConfirm } from "./confirms"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const STATS_PATH = "/api/v1/admin/users/u1/stats"

const setup = (stats: Record<string, unknown>) => {
  http.route(STATS_PATH, {
    networks_count: 0,
    runs_total: 0,
    runs_by_status: {},
    runs_by_backend: {},
    total_storage_bytes: 0,
    last_activity: null,
    ...stats,
  })
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <DeleteUserConfirm
        request={{ kind: "deleteUser", id: "u1", label: "maggie" }}
        onOpenChange={onOpenChange}
      />
    </Wrapper>,
  )
  return { onOpenChange }
}

const deleted = () => http.requests.find((r) => r.method === "DELETE")

describe("DeleteUserConfirm", () => {
  it("states what the cascade destroys", async () => {
    setup({ networks_count: 12, runs_total: 31, total_storage_bytes: 4_600_000_000 })
    expect(await screen.findByText(/12 networks and 31 runs/)).toBeInTheDocument()
    expect(screen.getByText(/cannot be undone/i)).toBeInTheDocument()
  })

  it("requires typing the username before deleting owned data", async () => {
    setup({ networks_count: 3, runs_total: 0 })
    await screen.findByText(/3 networks/)

    const confirm = screen.getByRole("button", { name: "Delete user" })
    expect(confirm).toBeDisabled()

    await userEvent.type(screen.getByRole("textbox"), "maggie")
    await waitFor(() => expect(confirm).toBeEnabled())

    await userEvent.click(confirm)
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/admin/users/u1"))
  })

  it("does not gate an account that owns nothing", async () => {
    const { onOpenChange } = setup({})
    expect(await screen.findByText(/owns no networks or runs/)).toBeInTheDocument()
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Delete user" }))
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/admin/users/u1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("offers nothing to click while the blast radius is still unknown", () => {
    // No stats yet means no cascade wording and, when it is owed, no phrase to type.
    setup({})
    expect(screen.getByRole("button", { name: "Delete user" })).toBeDisabled()
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = setup({ networks_count: 5 })
    await screen.findByText(/5 networks/)
    await userEvent.click(screen.getByRole("button", { name: "Keep user" }))
    expect(deleted()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })
})

describe("DeleteServiceAccountConfirm", () => {
  const renderDelete = () => {
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <DeleteServiceAccountConfirm
          request={{ kind: "deleteServiceAccount", id: "sa1", label: "ci-bot" }}
          onOpenChange={onOpenChange}
        />
      </Wrapper>,
    )
    return { onOpenChange }
  }

  it("revokes the key only once confirmed, then closes", async () => {
    const { onOpenChange } = renderDelete()
    await userEvent.click(screen.getByRole("button", { name: "Delete service account" }))
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/admin/service-accounts/sa1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = renderDelete()
    await userEvent.click(screen.getByRole("button", { name: "Keep account" }))
    expect(deleted()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })
})
