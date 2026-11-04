/**
 * Every destructive action ends at this dialog. Confirm reaches the action,
 * cancel does not, and the dialog holds itself open until the action settles.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { ApiError } from "@/lib/api/errors"
import { describe, expect, it, vi } from "vitest"
import { ConfirmDialog } from "./ConfirmDialog"

const setup = (props: Partial<Parameters<typeof ConfirmDialog>[0]> = {}) => {
  const action = vi.fn(() => Promise.resolve())
  const onOpenChange = vi.fn()
  render(
    <ConfirmDialog
      title="Delete network?"
      description="grid.nc will be removed."
      confirmLabel="Delete network"
      cancelLabel="Keep network"
      action={action}
      onOpenChange={onOpenChange}
      {...props}
    />,
  )
  return { action, onOpenChange }
}

/** A promise the test resolves by hand, standing in for a mutation in flight. */
const deferred = () => {
  let resolve!: () => void
  const promise = new Promise<void>((r) => {
    resolve = r
  })
  return { promise, resolve }
}

const confirmButton = () => screen.getByRole("button", { name: /delete network/i })
const cancelButton = () => screen.getByRole("button", { name: "Keep network" })

describe("ConfirmDialog", () => {
  it("shows its title and description without being opened first", () => {
    setup()
    expect(screen.getByText("Delete network?")).toBeInTheDocument()
    expect(screen.getByText("grid.nc will be removed.")).toBeInTheDocument()
  })

  it("runs the action on confirm", async () => {
    const { action } = setup()
    await userEvent.click(confirmButton())
    expect(action).toHaveBeenCalledOnce()
  })

  it("closes without acting on cancel", async () => {
    const { action, onOpenChange } = setup()
    await userEvent.click(cancelButton())
    expect(action).not.toHaveBeenCalled()
    // Base UI passes event details as a second argument; only the flag matters here.
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("takes the labels it is given", () => {
    setup({ confirmLabel: "Cancel run", cancelLabel: "Keep running", destructive: false })
    expect(screen.getByRole("button", { name: "Cancel run" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Keep running" })).toBeInTheDocument()
  })

  it("renders without a description", () => {
    setup({ description: undefined })
    expect(screen.queryByText("grid.nc will be removed.")).not.toBeInTheDocument()
  })

  it("puts both buttons out of reach and spins while the action is in flight", async () => {
    const { promise, resolve } = deferred()
    setup({ action: () => promise })
    expect(confirmButton().querySelector("svg")).toBeNull()

    await userEvent.click(confirmButton())

    await waitFor(() => expect(confirmButton()).toBeDisabled())
    expect(cancelButton()).toBeDisabled()
    expect(confirmButton().querySelector("svg")).not.toBeNull()

    resolve()
    await waitFor(() => expect(confirmButton()).toBeEnabled())
    expect(cancelButton()).toBeEnabled()
    expect(confirmButton().querySelector("svg")).toBeNull()
  })

  it("closes once when the action resolves", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(confirmButton())
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledOnce())
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("stays open on a rejection, shows the detail and re-enables both buttons", async () => {
    const { onOpenChange } = setup({
      action: () => Promise.reject(new ApiError(409, "Sole owner of 2 projects")),
    })
    await userEvent.click(confirmButton())
    expect(await screen.findByRole("alert")).toHaveTextContent("Sole owner of 2 projects")
    expect(confirmButton()).toBeEnabled()
    expect(cancelButton()).toBeEnabled()
    expect(onOpenChange).not.toHaveBeenCalled()
  })

  it("clears the error line when confirmed again", async () => {
    const d = deferred()
    const action = vi
      .fn<() => Promise<unknown>>()
      .mockRejectedValueOnce(new Error("boom"))
      .mockReturnValueOnce(d.promise)
    setup({ action })
    await userEvent.click(confirmButton())
    expect(await screen.findByRole("alert")).toHaveTextContent("boom")

    await userEvent.click(confirmButton())
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument())
    d.resolve()
  })

  it("ignores a request to close while the action is in flight", async () => {
    const { promise, resolve } = deferred()
    const { onOpenChange } = setup({ action: () => promise })

    await userEvent.click(confirmButton())
    await waitFor(() => expect(confirmButton()).toBeDisabled())
    await userEvent.keyboard("{Escape}")
    expect(onOpenChange).not.toHaveBeenCalled()

    resolve()
    await waitFor(() => expect(confirmButton()).toBeEnabled())
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(onOpenChange.mock.calls[0]?.[0]).toBe(false))
  })

  it("keeps confirm out of reach until the exact phrase is typed", async () => {
    const { action } = setup({ confirmPhrase: "grid.nc" })
    expect(confirmButton()).toBeDisabled()

    await userEvent.type(screen.getByRole("textbox"), "grid")
    expect(confirmButton()).toBeDisabled()

    await userEvent.type(screen.getByRole("textbox"), ".nc")
    await waitFor(() => expect(confirmButton()).toBeEnabled())

    await userEvent.click(confirmButton())
    expect(action).toHaveBeenCalledOnce()
  })

  it("keeps confirm out of reach while the caller is still loading its subject", () => {
    setup({ disabled: true })
    expect(confirmButton()).toBeDisabled()
  })
})
