import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { InsertChartDialog } from "./InsertChartDialog"

vi.mock("@/features/assistant", () => ({ requestNewChat: vi.fn() }))

const GOOD = `::chart{source="statistics" form="bar" networks='["a.record"]'}`

function mount() {
  const insert = vi.fn()
  const onOpenChange = vi.fn()
  render(<InsertChartDialog projectId="p" insert={insert} open onOpenChange={onOpenChange} />)
  return { insert, onOpenChange }
}

describe("InsertChartDialog", () => {
  it("inserts a pasted directive", async () => {
    const { insert, onOpenChange } = mount()
    await userEvent.click(screen.getByLabelText("Chart directive"))
    await userEvent.paste(GOOD)
    await userEvent.click(screen.getByRole("button", { name: "Insert" }))
    expect(insert).toHaveBeenCalledWith(GOOD)
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it("refuses an incomplete one, naming what is missing", async () => {
    const { insert } = mount()
    await userEvent.click(screen.getByLabelText("Chart directive"))
    await userEvent.paste(`::chart{source="statistics"}`)
    await userEvent.click(screen.getByRole("button", { name: "Insert" }))
    expect(screen.getByRole("alert")).toHaveTextContent("no networks")
    expect(insert).not.toHaveBeenCalled()
  })
})
