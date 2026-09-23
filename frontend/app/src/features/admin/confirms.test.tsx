/**
 * Deleting a user cascades their personal project away with the account, but
 * shared projects and networks they could reach stay, and a project they own
 * alone (other than the personal one) refuses the delete with a 409. These
 * tests pin that wording and the refusal path.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { DeleteSessionConfirm, DeleteUserConfirm } from "./confirms"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const setup = () => {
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
  it("states what deleting the account removes and keeps", () => {
    setup()
    expect(
      screen.getByText(/personal project and everything in it will be deleted/),
    ).toBeInTheDocument()
    expect(screen.getByText(/transferred or deleted/)).toBeInTheDocument()
  })

  it("deletes on confirm", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Delete user" }))
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/admin/users/u1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("renders the sole-owner refusal detail verbatim on a 409", async () => {
    setup()
    http.reply({ detail: "User still owns 2 project(s)" }, 409)

    await userEvent.click(screen.getByRole("button", { name: "Delete user" }))
    expect(await screen.findByText("User still owns 2 project(s)")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Delete user" })).toBeInTheDocument()
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Keep user" }))
    expect(deleted()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })
})

describe("DeleteSessionConfirm", () => {
  const setupSession = (admin?: boolean) => {
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <DeleteSessionConfirm
          request={{ kind: "deleteSession", id: "s1", label: "Grid study", admin }}
          onOpenChange={onOpenChange}
        />
      </Wrapper>,
    )
    return { onOpenChange }
  }

  it("shows Delete chat? with the labelled description", () => {
    setupSession()
    expect(screen.getByText("Delete chat?")).toBeInTheDocument()
    expect(screen.getByText(/“Grid study” and its messages are removed permanently/)).toBeInTheDocument()
  })

  it("deletes through the user endpoint once confirmed, without admin", async () => {
    const { onOpenChange } = setupSession()
    expect(deleted()).toBeUndefined()

    await userEvent.click(screen.getByRole("button", { name: "Delete chat" }))
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/agent/sessions/s1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("deletes through the admin endpoint when admin is true", async () => {
    const { onOpenChange } = setupSession(true)
    expect(deleted()).toBeUndefined()

    await userEvent.click(screen.getByRole("button", { name: "Delete chat" }))
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/admin/sessions/s1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = setupSession()
    await userEvent.click(screen.getByRole("button", { name: "Keep chat" }))
    expect(deleted()).toBeUndefined()
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })
})
