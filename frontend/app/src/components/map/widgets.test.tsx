/** The engine's legend widgets, plain data in and markup out. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { BasemapItems } from "./BasemapItems"
import { ColormapBar } from "./ColormapBar"
import { LadderLegend } from "./LadderLegend"

const format = (v: number, unit: string) => `${v} ${unit}`

const circles = [
  { value: 900, radiusPx: 36 },
  { value: 200, radiusPx: 18 },
]
const line = { value: 500, widthPx: 8 }

describe("LadderLegend", () => {
  it("renders one circle per reference, nested on one baseline, and the line at its width", () => {
    const { container } = render(
      <LadderLegend
        circles={circles}
        line={line}
        split={false}
        unit="MW"
        maxRadiusPx={36}
        format={format}
      />,
    )
    const drawn = container.querySelectorAll("circle")
    expect(drawn).toHaveLength(2)
    expect(container.querySelectorAll("path")).toHaveLength(0)
    expect(Array.from(drawn).map((c) => Number(c.getAttribute("r")))).toEqual([36, 18])
    // bottoms share the baseline: cy + r is the same for both
    const bottoms = Array.from(drawn).map(
      (c) => Number(c.getAttribute("cy")) + Number(c.getAttribute("r")),
    )
    expect(bottoms[0]).toBe(bottoms[1])
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("200 MW")).toBeInTheDocument()
    const ref = container.querySelector("svg[data-slot=line-reference] line")
    expect(ref?.getAttribute("stroke-width")).toBe("8")
    expect(screen.getByText("500 MW")).toBeInTheDocument()
  })

  it("draws upper semicircles sitting on the baseline when split", () => {
    const { container } = render(
      <LadderLegend
        circles={circles}
        line={null}
        split
        unit="MW"
        maxRadiusPx={36}
        format={format}
      />,
    )
    expect(container.querySelectorAll("circle")).toHaveLength(0)
    const paths = container.querySelectorAll("path")
    expect(paths).toHaveLength(2)
    expect(paths[0].getAttribute("d")).toBe("M 1 43 A 36 36 0 0 1 73 43")
    expect(paths[1].getAttribute("d")).toBe("M 19 43 A 18 18 0 0 1 55 43")
  })

  it("formats the line with lineUnit when given", () => {
    render(
      <LadderLegend
        circles={[]}
        line={line}
        split={false}
        unit="MW"
        lineUnit="MVA"
        maxRadiusPx={36}
        format={format}
      />,
    )
    expect(screen.getByText("500 MVA")).toBeInTheDocument()
  })

  it("keeps the cell height from maxRadiusPx, not the drawn radii", () => {
    const small = [{ value: 10, radiusPx: 4 }]
    const big = render(
      <LadderLegend
        circles={circles}
        line={null}
        split={false}
        unit="MW"
        maxRadiusPx={36}
        format={format}
      />,
    )
    const bigSvg = big.container.querySelector("circle")!.closest("svg")!
    big.unmount()
    const { container } = render(
      <LadderLegend
        circles={small}
        line={null}
        split={false}
        unit="MW"
        maxRadiusPx={36}
        format={format}
      />,
    )
    const smallSvg = container.querySelector("circle")!.closest("svg")!
    expect(smallSvg.getAttribute("height")).toBe(bigSvg.getAttribute("height"))
  })

  it("renders nothing without references", () => {
    const { container } = render(
      <LadderLegend
        circles={[]}
        line={null}
        split={false}
        unit="MW"
        maxRadiusPx={36}
        format={format}
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })
})

describe("ColormapBar", () => {
  it("paints the gradient and formats both ends", () => {
    const { container } = render(
      <ColormapBar
        label="Voltage"
        unit="kV"
        min={110}
        max={380}
        gradient="linear-gradient(90deg, red, blue)"
        format={format}
      />,
    )
    const bar = container.querySelector("[data-slot=colorbar-gradient]") as HTMLElement
    expect(bar.style.background).toContain("linear-gradient")
    expect(screen.getByText("Voltage")).toBeInTheDocument()
    expect(screen.getByText("kV")).toBeInTheDocument()
    expect(screen.getByText("110 kV")).toBeInTheDocument()
    expect(screen.getByText("380 kV")).toBeInTheDocument()
  })
})

describe("BasemapItems", () => {
  it("marks the current value checked and reports a pick", async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Layers</DropdownMenuTrigger>
        <DropdownMenuContent>
          <BasemapItems value="dark" onChange={onChange} />
        </DropdownMenuContent>
      </DropdownMenu>,
    )
    expect(await screen.findByText("Basemap")).toBeInTheDocument()
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toHaveAttribute(
      "aria-checked",
      "true",
    )
    expect(screen.getByRole("menuitemradio", { name: "Light" })).toHaveAttribute(
      "aria-checked",
      "false",
    )
    await user.click(screen.getByRole("menuitemradio", { name: "None" }))
    expect(onChange).toHaveBeenCalledWith("none")
  })
})
