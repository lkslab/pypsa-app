/**
 * The width field, which is the one place a fraction is typed. Every state on the way
 * to "0.33" is out of range, so a field that judged each keystroke would rewrite what
 * was typed and put the value out of reach — the steppers would be the only way in.
 *
 * The keystrokes are `fireEvent.change`, since jsdom supports no selection on a number
 * input and so userEvent cannot clear one.
 */
import { fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { BlockDialog } from "./BlockDialog"
import type { ChartBlock } from "./blocks"

const chart: ChartBlock = {
  type: "chart",
  id: "b1",
  title: "Capex",
  statistic: "capex",
  viz: "bar",
  width: 0.5,
  parameters: {},
}

const open = (onSubmit = vi.fn()) => {
  render(<BlockDialog open onOpenChange={vi.fn()} block={chart} onSubmit={onSubmit} />)
  return { onSubmit }
}

/** Width lives under the collapsed Advanced section, so the field-level tests open it first. */
const openAdvanced = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(screen.getByText("Advanced"))
  return screen.getByLabelText("Width")
}

const save = (user: ReturnType<typeof userEvent.setup>) =>
  user.click(screen.getByRole("button", { name: "Save" }))

describe("block dialog", () => {
  it("closes via Cancel without submitting", async () => {
    const user = userEvent.setup()
    const { onSubmit } = open()

    await user.click(screen.getByRole("button", { name: "Cancel" }))
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it("disables Save until a statistic is chosen", () => {
    const noStatistic: ChartBlock = { ...chart, statistic: "" as ChartBlock["statistic"] }
    render(<BlockDialog open onOpenChange={vi.fn()} block={noStatistic} onSubmit={vi.fn()} />)

    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled()
  })
})

describe("block dialog width", () => {
  it("takes a fraction typed a character at a time", async () => {
    const user = userEvent.setup()
    const { onSubmit } = open()
    const width = await openAdvanced(user)

    // "0" and "0." are both out of range, and both have to stay on screen.
    fireEvent.change(width, { target: { value: "0" } })
    expect(width).toHaveValue(0)
    fireEvent.change(width, { target: { value: "0.33" } })
    expect(width).toHaveValue(0.33)

    await save(user)
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ width: 0.33 }))
  })

  it("keeps the width in force when the field is left out of range", async () => {
    const user = userEvent.setup()
    const { onSubmit } = open()
    const width = await openAdvanced(user)

    fireEvent.change(width, { target: { value: "5" } })
    fireEvent.blur(width)
    expect(width).toHaveValue(0.5)

    await save(user)
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ width: 0.5 }))
  })
})
