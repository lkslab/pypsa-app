import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { PickerGroup } from "./model"
import { SourcePicker } from "./picker"

const GROUPS: PickerGroup[] = [
  {
    label: "Statistics",
    items: [
      {
        ref: { kind: "statistic", name: "opt" },
        label: "Optimal capacity",
        unit: "MW",
        timeVarying: false,
      },
      {
        ref: { kind: "statistic", name: "transmission" },
        label: "Flow",
        unit: null,
        timeVarying: true,
      },
      { ref: { kind: "statistic", name: "cost" }, label: "Cost", unit: "EUR", timeVarying: false },
    ],
  },
  {
    label: "Bus attributes",
    items: [
      {
        ref: { kind: "attribute", component: "Bus", name: "x" },
        label: "X",
        unit: null,
        timeVarying: false,
      },
    ],
  },
]

function renderPicker(overrides: Partial<Parameters<typeof SourcePicker>[0]> = {}) {
  const onChange = vi.fn()
  const utils = render(
    <SourcePicker groups={GROUPS} value={null} onChange={onChange} {...overrides} />,
  )
  return { onChange, ...utils }
}

describe("SourcePicker", () => {
  it("renders a listbox with group headings and a leading None entry", () => {
    renderPicker()
    expect(screen.getByRole("listbox")).toBeInTheDocument()
    expect(screen.getByText("Statistics")).toBeInTheDocument()
    expect(screen.getByText("Bus attributes")).toBeInTheDocument()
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

  it("renders no disabled rows and no needs-a-solve hint", () => {
    renderPicker()
    for (const option of screen.getAllByRole("option")) expect(option).toBeEnabled()
    expect(screen.queryByText(/needs a solve/)).not.toBeInTheDocument()
  })

  it("fires onChange with the item's ref when an item is clicked", () => {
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
    expect(screen.getByRole("option", { name: /Optimal capacity/ })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(screen.getByRole("option", { name: /None/ })).toHaveAttribute("aria-selected", "false")
    expect(screen.getByRole("option", { name: /^X$/ })).toHaveAttribute("aria-selected", "false")
  })

  it("marks None selected when value is null", () => {
    renderPicker({ value: null })
    expect(screen.getByRole("option", { name: /None/ })).toHaveAttribute("aria-selected", "true")
  })
})
