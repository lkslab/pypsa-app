/** The legend card over `buildLegend`'s output. */
import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { Legend } from "./legend"
import { MapLegend } from "./legend-card"

function legendOf(overrides: Partial<Legend> = {}): Legend {
  return {
    title: "Optimal capacity",
    busUnit: "MW",
    branchUnit: "MW",
    branchLabel: null,
    branchColorLabel: null,
    branchColorUnit: "",
    flowUnit: "",
    entries: [
      { carrier: "wind", name: "Wind", color: "#111111", hidden: false },
      { carrier: "solar", name: "Solar", color: "#222222", hidden: true },
    ],
    references: {
      circles: [
        { value: 900, radiusPx: 36 },
        { value: 200, radiusPx: 18 },
      ],
      line: { value: 500, widthPx: 8 },
    },
    colorbars: [],
    split: false,
    maxRadiusPx: 36,
    hasContent: true,
    ...overrides,
  }
}

describe("MapLegend", () => {
  it("renders the title, unit and entries, and toggles a carrier by click", () => {
    const onToggle = vi.fn()
    render(<MapLegend legend={legendOf()} onToggle={onToggle} />)
    expect(screen.getByText("Optimal capacity")).toBeInTheDocument()
    expect(screen.getByText("MW")).toBeInTheDocument()
    screen.getByText("Wind").closest("button")!.click()
    expect(onToggle).toHaveBeenCalledWith("wind")
    expect(screen.getByText("Solar").closest("button")!.className).not.toBe(
      screen.getByText("Wind").closest("button")!.className,
    )
  })

  it("formats the ladder references in the bus and branch units", () => {
    const { container } = render(
      <MapLegend legend={legendOf({ branchUnit: "currency" })} onToggle={vi.fn()} />,
    )
    expect(container.querySelectorAll("circle")).toHaveLength(2)
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(
      container.querySelector("svg[data-slot=line-reference] line")!.getAttribute("stroke-width"),
    ).toBe("8")
    expect(screen.getByText("500")).toBeInTheDocument()
  })

  it("renders a colorbar per by-value channel with formatted ends", () => {
    render(
      <MapLegend
        legend={legendOf({
          entries: [],
          references: { circles: [], line: null },
          colorbars: [
            {
              label: "Capacity",
              unit: "MW",
              min: 0,
              max: 12500,
              gradient: "linear-gradient(to right, red, blue)",
            },
          ],
        })}
        onToggle={vi.fn()}
      />,
    )
    expect(screen.getByText("Capacity")).toBeInTheDocument()
    expect(screen.getByText("12.5 GW")).toBeInTheDocument()
  })

  it("caps the entries at 12 with a non-interactive +N more row", () => {
    const many = Array.from({ length: 13 }, (_, i) => ({
      carrier: `c${i}`,
      name: `Carrier ${i}`,
      color: "#000000",
      hidden: false,
    }))
    render(<MapLegend legend={legendOf({ entries: many })} onToggle={vi.fn()} />)
    expect(screen.getByText("Carrier 11")).toBeInTheDocument()
    expect(screen.queryByText("Carrier 12")).not.toBeInTheDocument()
    expect(screen.getByText("+1 more").closest("button")).toBeNull()
  })

  it("renders nothing without content", () => {
    const { container } = render(
      <MapLegend legend={legendOf({ hasContent: false })} onToggle={vi.fn()} />,
    )
    expect(container.firstChild).toBeNull()
  })
})
