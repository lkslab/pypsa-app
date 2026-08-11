/**
 * Every destructive action in the app ends at this dialog, and it mounts already
 * open because the dialog store decides when it exists. What matters is that the
 * confirm button reaches onConfirm and that cancel does not.
 */
import { render, screen } from "@testing-library/react"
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
      onConfirm={onConfirm}
      onOpenChange={onOpenChange}
      {...props}
    />,
  )
  return { onConfirm, onOpenChange }
}

describe("ConfirmDialog", () => {
  it("shows its title and description without being opened first", () => {
    setup()
    expect(screen.getByText("Delete network?")).toBeInTheDocument()
    expect(screen.getByText("grid.nc will be removed.")).toBeInTheDocument()
  })

  it("runs the action on confirm", async () => {
    const { onConfirm } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Delete" }))
    expect(onConfirm).toHaveBeenCalledOnce()
  })

  it("closes without acting on cancel", async () => {
    const { onConfirm, onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(onConfirm).not.toHaveBeenCalled()
    // Base UI passes event details as a second argument; only the flag matters here.
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("takes custom labels", () => {
    setup({ confirmLabel: "Cancel run", cancelLabel: "Keep running", destructive: false })
    expect(screen.getByRole("button", { name: "Cancel run" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Keep running" })).toBeInTheDocument()
  })

  it("renders without a description", () => {
    setup({ description: undefined })
    expect(screen.queryByText("grid.nc will be removed.")).not.toBeInTheDocument()
  })
})
