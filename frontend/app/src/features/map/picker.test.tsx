import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { PickerGroup } from "./encoding"
import { SourcePicker } from "./picker"

const GROUPS: PickerGroup[] = [
  {
    label: "Statistics",
    items: [
      { ref: { kind: "statistic", name: "opt" }, label: "Optimal capacity", unit: "MW", timeVarying: false, locked: false },
      { ref: { kind: "statistic", name: "flow" }, label: "Flow", unit: null, timeVarying: true, locked: false },
      { ref: { kind: "statistic", name: "cost" }, label: "Cost", unit: "EUR", timeVarying: false, locked: true },
    ],
  },
  {
    label: "Bus columns",
    items: [{ ref: { kind: "column", component: "Bus", name: "x" }, label: "X", unit: null, timeVarying: false, locked: false }],
  },
]

function renderPicker(overrides: Partial<Parameters<typeof SourcePicker>[0]> = {}) {
  const onChange = vi.fn()
  const utils = render(<SourcePicker groups={GROUPS} value={null} onChange={onChange} {...overrides} />)
  return { onChange, ...utils }
}

describe("SourcePicker", () => {
  it("renders a listbox with group headings and a leading None entry", () => {
    renderPicker()
    expect(screen.getByRole("listbox")).toBeInTheDocument()
    expect(screen.getByText("Statistics")).toBeInTheDocument()
    expect(screen.getByText("Bus columns")).toBeInTheDocument()
    expect(screen.getByRole("option", { name: /None/ })).toBeInTheDocument()
    expect(screen.getByText("Optimal capacity")).toBeInTheDocument()
    expect(screen.getByText("X")).toBeInTheDocument()
  })

  it("shows the unit in muted text when non-null", () => {
    renderPicker()
    expect(screen.getByText("MW")).toBeInTheDocument()
  })

  it("renders no unit span for a null-unit item", () => {
    renderPicker()
    // "Flow" (unit: null) renders no separate unit span, only its own label
    // text plus the time-varying marker (an icon, contributing no text).
    expect(screen.getByRole("option", { name: /^Flow/ }).textContent).toBe("Flow")
  })

  it("shows the time-varying marker only for time-varying items", () => {
    renderPicker()
    expect(screen.getByLabelText("time-varying")).toBeInTheDocument()
  })

  it("marks a locked item disabled, showing the lock hint, and clicking it does not fire onChange", () => {
    const { onChange } = renderPicker()
    const lockedOption = screen.getByRole("option", { name: /Cost/ })
    expect(lockedOption).toBeDisabled()
    expect(screen.getByText("needs a solve")).toBeInTheDocument()
    lockedOption.click()
    expect(onChange).not.toHaveBeenCalled()
  })

  it("fires onChange with the item's ref when a non-locked item is clicked", () => {
    const { onChange } = renderPicker()
    screen.getByRole("option", { name: /Optimal capacity/ }).click()
    expect(onChange).toHaveBeenCalledWith({ kind: "statistic", name: "opt" })
  })

  it("fires onChange with null when None is clicked", () => {
    const { onChange } = renderPicker({ value: { kind: "statistic", name: "opt" } })
    screen.getByRole("option", { name: /None/ }).click()
    expect(onChange).toHaveBeenCalledWith(null)
  })

  it("marks the current value's item selected via aria-selected", () => {
    renderPicker({ value: { kind: "statistic", name: "opt" } })
    expect(screen.getByRole("option", { name: /Optimal capacity/ })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByRole("option", { name: /None/ })).toHaveAttribute("aria-selected", "false")
    expect(screen.getByRole("option", { name: /^X$/ })).toHaveAttribute("aria-selected", "false")
  })

  it("marks None selected when value is null", () => {
    renderPicker({ value: null })
    expect(screen.getByRole("option", { name: /None/ })).toHaveAttribute("aria-selected", "true")
  })

  it("never hides a locked item", () => {
    renderPicker()
    expect(screen.getByRole("option", { name: /Cost/ })).toBeInTheDocument()
  })
})
