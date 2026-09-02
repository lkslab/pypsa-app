/**
 * Every destructive action in the app ends at this dialog, and it mounts already
 * open because the dialog store decides when it exists. What matters is that the
 * confirm button reaches onConfirm, that cancel does not, and that the dialog
 * holds itself open — buttons out of reach — until the action it started settles.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { ConfirmDialog } from "./ConfirmDialog"

const setup = (props: Partial<Parameters<typeof ConfirmDialog>[0]> = {}) => {
  const onConfirm = vi.fn()
  const onOpenChange = vi.fn()
  render(
    <ConfirmDialog
      title="Delete network?"
      description="grid.nc will be removed."
      confirmLabel="Delete network"
      cancelLabel="Keep network"
      onConfirm={onConfirm}
      onOpenChange={onOpenChange}
      {...props}
    />,
  )
  return { onConfirm, onOpenChange }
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
    const { onConfirm } = setup()
    await userEvent.click(confirmButton())
    expect(onConfirm).toHaveBeenCalledOnce()
  })

  it("closes without acting on cancel", async () => {
    const { onConfirm, onOpenChange } = setup()
    await userEvent.click(cancelButton())
    expect(onConfirm).not.toHaveBeenCalled()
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
    setup({ onConfirm: () => promise })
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

  it("re-enables after the caller swallows the failure, so the confirm can be retried", async () => {
    setup({ onConfirm: () => Promise.reject(new Error("boom")).catch(() => {}) })
    await userEvent.click(confirmButton())
    await waitFor(() => expect(confirmButton()).toBeEnabled())
  })

  it("ignores a request to close while the action is in flight", async () => {
    const { promise, resolve } = deferred()
    const { onOpenChange } = setup({ onConfirm: () => promise })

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
    const { onConfirm } = setup({ confirmPhrase: "grid.nc" })
    expect(confirmButton()).toBeDisabled()

    await userEvent.type(screen.getByRole("textbox"), "grid")
    expect(confirmButton()).toBeDisabled()

    await userEvent.type(screen.getByRole("textbox"), ".nc")
    await waitFor(() => expect(confirmButton()).toBeEnabled())

    await userEvent.click(confirmButton())
    expect(onConfirm).toHaveBeenCalledOnce()
  })

  it("keeps confirm out of reach while the caller is still loading its subject", () => {
    setup({ disabled: true })
    expect(confirmButton()).toBeDisabled()
  })
})
