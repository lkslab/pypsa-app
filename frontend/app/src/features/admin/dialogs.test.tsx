/** The admin form dialogs: what each one posts, when it closes, and the password length hint. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { CreateUserDialog, ResetPasswordDialog } from "./dialogs"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const posted = () => apiRequests(http).find((r) => r.method === "POST")

describe("CreateUserDialog", () => {
  it("posts the entered user and closes on 201", async () => {
    http.route("/api/v1/admin/users", { id: "u9", username: "maggie" }, 201)
    const onOpenChange = vi.fn()
    renderApp(<CreateUserDialog request={{ kind: "create-user" }} onOpenChange={onOpenChange} />, {
      stub: http,
    })

    await userEvent.type(screen.getByLabelText("Username"), "maggie")
    await userEvent.type(screen.getByLabelText(/Email/), "maggie@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "s3cretpass")
    await userEvent.click(screen.getByRole("button", { name: "Admin" }))
    await userEvent.click(screen.getByRole("button", { name: "Create user" }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(posted()?.path).toBe("/api/v1/admin/users")
    expect(posted()?.body).toEqual({
      username: "maggie",
      email: "maggie@example.org",
      password: "s3cretpass",
      role: "admin",
    })
  })
})

describe("ResetPasswordDialog", () => {
  const setup = () => {
    const onOpenChange = vi.fn()
    renderApp(
      <ResetPasswordDialog
        request={{ kind: "reset-password", id: "u1", label: "maggie" }}
        onOpenChange={onOpenChange}
      />,
      { stub: http },
    )
    return { onOpenChange }
  }

  it("posts the new password for the requested user and closes", async () => {
    http.route("/api/v1/admin/users/u1/reset-password", null, 204)
    const { onOpenChange } = setup()

    await userEvent.type(screen.getByLabelText("New password"), "s3cretpass")
    await userEvent.click(screen.getByRole("button", { name: "Reset password" }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(posted()?.path).toBe("/api/v1/admin/users/u1/reset-password")
    expect(posted()?.body).toEqual({ password: "s3cretpass" })
  })

  it("turns the length hint into an error below 8 characters", async () => {
    setup()
    expect(screen.getByText("At least 8 characters.")).not.toHaveAttribute("role", "alert")

    await userEvent.type(screen.getByLabelText("New password"), "short")

    expect(await screen.findByRole("alert")).toHaveTextContent("At least 8 characters.")
    expect(screen.getByRole("button", { name: "Reset password" })).toBeDisabled()
  })
})
