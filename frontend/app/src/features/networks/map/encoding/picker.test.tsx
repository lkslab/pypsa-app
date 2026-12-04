import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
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
        description: null,
      },
      {
        ref: { kind: "statistic", name: "transmission" },
        label: "Flow",
        unit: null,
        timeVarying: true,
        description: null,
      },
      {
        ref: { kind: "statistic", name: "cost" },
        label: "Cost",
        unit: "EUR",
        timeVarying: false,
        description: null,
      },
    ],
  },
  {
    label: "Bus attributes",
    items: [
      {
        ref: { kind: "attribute", component: "Bus", name: "x" },
        label: "x",
        unit: null,
        timeVarying: false,
        description: "Longitude of the bus",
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
    expect(screen.getByText("x")).toBeInTheDocument()
  })

  it("gives a row with a description a tooltip, and a row without none", async () => {
    renderPicker()
    const withDescription = screen.getByText("x")
    expect(withDescription).toHaveAttribute("data-slot", "tooltip-trigger")
    expect(screen.getByText("Cost")).not.toHaveAttribute("data-slot", "tooltip-trigger")
    await userEvent.hover(withDescription)
    expect((await screen.findAllByText("Longitude of the bus")).length).toBeGreaterThan(0)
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
    expect(screen.getByRole("option", { name: /^x$/ })).toHaveAttribute("aria-selected", "false")
  })

  it("marks None selected when value is null", () => {
    renderPicker({ value: null })
    expect(screen.getByRole("option", { name: /None/ })).toHaveAttribute("aria-selected", "true")
  })
})
