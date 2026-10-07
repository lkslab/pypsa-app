/** The tile grid: one pressed-state button per study type, single select, re-click clears. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { STUDY_TYPES } from "./study-types"
import { StudyTypeTiles } from "./StudyTypeTiles"

describe("StudyTypeTiles", () => {
  it("renders the sixteen tiles in order, each with an icon", () => {
    render(<StudyTypeTiles value={null} onChange={vi.fn()} />)

    const group = screen.getByRole("group", { name: "Study type" })
    const buttons = group.querySelectorAll("button")
    expect([...buttons].map((b) => b.textContent)).toEqual(STUDY_TYPES.map((t) => t.label))
    expect(buttons).toHaveLength(16)
    for (const b of buttons) expect(b.querySelector("svg")).toBeTruthy()
  })

  it("marks the selected tile pressed and toggles it off on a second click", async () => {
    const onChange = vi.fn()
    render(<StudyTypeTiles value="transmission-planning" onChange={onChange} />)

    expect(screen.getByRole("button", { name: "Transmission planning", pressed: true })).toBeTruthy()
    expect(screen.getAllByRole("button", { pressed: true })).toHaveLength(1)

    await userEvent.click(screen.getByRole("button", { name: "Transmission planning" }))
    expect(onChange).toHaveBeenLastCalledWith(null)

    await userEvent.click(screen.getByRole("button", { name: "Asset cost-benefit" }))
    expect(onChange).toHaveBeenLastCalledWith("asset-cost-benefit")
  })
})
