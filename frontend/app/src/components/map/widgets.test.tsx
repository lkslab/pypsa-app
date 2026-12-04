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
import { BasemapMenu, HoverShell, PaletteShell } from "./shells"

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

describe("PaletteShell and BasemapMenu", () => {
  it("renders its children in the pill", () => {
    render(
      <PaletteShell className="z-raised">
        <button type="button">Fit</button>
      </PaletteShell>,
    )
    const pill = screen.getByRole("button", { name: "Fit" }).parentElement
    expect(pill).toHaveClass("rounded-full", "bottom-4", "z-raised")
  })

  it("opens the light, dark and none items", async () => {
    const user = userEvent.setup()
    render(
      <PaletteShell>
        <BasemapMenu />
      </PaletteShell>,
    )
    await user.click(screen.getByRole("button", { name: "Basemap" }))
    expect(await screen.findByRole("menuitemradio", { name: "Light" })).toBeInTheDocument()
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toBeInTheDocument()
    expect(screen.getByRole("menuitemradio", { name: "None" })).toBeInTheDocument()
  })
})

describe("HoverShell", () => {
  const frame = { width: 400, height: 200 }
  const shell = (x: number, y: number, f = frame) => {
    render(
      <HoverShell x={x} y={y} frame={f} className="max-w-60">
        <span>body</span>
      </HoverShell>,
    )
    return screen.getByTestId("map-hover")
  }

  it("renders its children and sets the cursor variables", () => {
    const el = shell(10, 20)
    expect(el).toHaveTextContent("body")
    expect(el).toHaveClass("pointer-events-none", "max-w-60")
    expect(el.style.getPropertyValue("--x")).toBe("10px")
    expect(el.style.getPropertyValue("--y")).toBe("20px")
  })

  it.each([
    [100, 50, false, false],
    [300, 50, true, false],
    [100, 150, false, true],
    [300, 150, true, true],
  ])("flips at (%i, %i): left %s, top %s", (x, y, left, top) => {
    const el = shell(x, y)
    expect(el.classList.contains("-translate-x-full")).toBe(left)
    expect(el.classList.contains("-ml-3")).toBe(left)
    expect(el.classList.contains("ml-3")).toBe(!left)
    expect(el.classList.contains("-translate-y-full")).toBe(top)
    expect(el.classList.contains("-mt-3")).toBe(top)
    expect(el.classList.contains("mt-3")).toBe(!top)
  })

  it("does not flip in a zero-size frame", () => {
    const el = shell(300, 150, { width: 0, height: 0 })
    expect(el).toHaveClass("ml-3", "mt-3")
    expect(el).not.toHaveClass("-translate-x-full")
    expect(el).not.toHaveClass("-translate-y-full")
  })
})
