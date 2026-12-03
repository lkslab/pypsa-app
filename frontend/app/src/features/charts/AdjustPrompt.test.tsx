/** `AdjustPrompt`: one input in a popover whose Send hands the exact chat message to `onSend`. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { AdjustPrompt } from "./AdjustPrompt"

const target = {
  surface: "board",
  board: "network",
  scopeId: "a/b.nc",
  boardName: "base",
  entryId: "e1",
} as const

const mount = (onSend = vi.fn()) => {
  render(<AdjustPrompt title="Capacity" target={target} onSend={onSend} />)
  return onSend
}

describe("AdjustPrompt", () => {
  it("sends the exact message and closes the popover", async () => {
    const user = userEvent.setup()
    const onSend = mount()
    await user.click(screen.getByRole("button", { name: "Adjust" }))
    await user.type(screen.getByRole("textbox"), "only the winter weeks")
    await user.click(screen.getByRole("button", { name: "Send" }))
    expect(onSend).toHaveBeenCalledWith(
      'Adjust the figure "Capacity" on base (board network a/b.nc, entry e1): only the winter weeks',
    )
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()
  })

  it("names the icon variant Adjust in chat", () => {
    render(<AdjustPrompt title="Capacity" target={target} onSend={vi.fn()} variant="icon" />)
    expect(screen.getByRole("button", { name: "Adjust in chat" })).toBeInTheDocument()
  })

  it("disables Send while the input is empty or whitespace", async () => {
    const user = userEvent.setup()
    const onSend = mount()
    await user.click(screen.getByRole("button", { name: "Adjust" }))
    const send = screen.getByRole("button", { name: "Send" })
    expect(send).toBeDisabled()
    await user.type(screen.getByRole("textbox"), "   ")
    expect(send).toBeDisabled()
    expect(onSend).not.toHaveBeenCalled()
  })
})
