/** The tile grid: one button per study type, a click hands the parent its id, the picked one is pressed. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { STUDY_TYPES } from "./study-types"
import { StudyTypeTiles } from "./StudyTypeTiles"

describe("StudyTypeTiles", () => {
  it("renders the sixteen tiles in order, each with an icon", () => {
    render(<StudyTypeTiles picked={null} onPick={vi.fn()} />)

    const group = screen.getByRole("group", { name: "Study type" })
    const buttons = group.querySelectorAll("button")
    expect([...buttons].map((b) => b.textContent)).toEqual(STUDY_TYPES.map((t) => t.label))
    expect(buttons).toHaveLength(16)
    for (const b of buttons) expect(b.querySelector("svg")).toBeTruthy()
  })

  it("draws every icon two-tone, its own glyph, hidden from the accessible name", () => {
    render(<StudyTypeTiles picked={null} onPick={vi.fn()} />)

    const svgs = [...screen.getByRole("group", { name: "Study type" }).querySelectorAll("svg")]
    for (const svg of svgs) {
      expect(svg).toHaveAttribute("aria-hidden", "true")
      expect(svg).toHaveAttribute("stroke", "currentColor")
      expect(svg.querySelector('[class*="-chart-"]')).toBeTruthy()
    }
    expect(new Set(svgs.map((s) => s.innerHTML)).size).toBe(16)
  })

  it("hands the clicked tile's id to the parent, null for the picked one clicked again", async () => {
    const onPick = vi.fn()
    const { rerender } = render(<StudyTypeTiles picked={null} onPick={onPick} />)
    expect(screen.queryAllByRole("button", { pressed: true })).toHaveLength(0)

    await userEvent.click(screen.getByRole("button", { name: "Transmission planning" }))
    expect(onPick).toHaveBeenLastCalledWith("transmission-planning")

    rerender(<StudyTypeTiles picked="transmission-planning" onPick={onPick} />)
    const pressed = screen.getAllByRole("button", { pressed: true })
    expect(pressed.map((b) => b.textContent)).toEqual(["Transmission planning"])

    await userEvent.click(screen.getByRole("button", { name: "Asset cost-benefit" }))
    expect(onPick).toHaveBeenLastCalledWith("asset-cost-benefit")
    await userEvent.click(screen.getByRole("button", { name: "Transmission planning" }))
    expect(onPick).toHaveBeenLastCalledWith(null)
  })
})
