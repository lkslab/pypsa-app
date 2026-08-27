/**
 * The shared detail-view lens toggle, a segmented control switching between peer
 * lenses of one entity. These tests pin the option rendering, the selected state,
 * change on click and the icon-optional case.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Map as MapIcon, Table2 } from "lucide-react"
import { describe, expect, it, vi } from "vitest"
import { LensToggle, type LensOption } from "./LensToggle"

const NETWORK_LENSES: LensOption<"map" | "tables">[] = [
  { id: "map", label: "Map", icon: MapIcon },
  { id: "tables", label: "Tables", icon: Table2 },
]

const REPORT_LENSES: LensOption<"read" | "live" | "source">[] = [
  { id: "read", label: "Read" },
  { id: "live", label: "Live" },
  { id: "source", label: "Source" },
]

describe("LensToggle", () => {
  it("renders one button per option with its label", () => {
    render(<LensToggle options={NETWORK_LENSES} value="map" onChange={() => {}} />)
    expect(screen.getByRole("button", { name: "Map" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Tables" })).toBeInTheDocument()
  })

  it("marks the value item as selected", () => {
    render(<LensToggle options={NETWORK_LENSES} value="tables" onChange={() => {}} />)
    expect(screen.getByRole("button", { name: "Tables" })).toHaveAttribute("data-pressed")
    expect(screen.getByRole("button", { name: "Map" })).not.toHaveAttribute("data-pressed")
  })

  it("fires onChange with the id when a non-active item is clicked", async () => {
    const onChange = vi.fn()
    render(<LensToggle options={NETWORK_LENSES} value="map" onChange={onChange} />)
    await userEvent.click(screen.getByRole("button", { name: "Tables" }))
    expect(onChange).toHaveBeenCalledWith("tables")
  })

  it("ignores a change that would clear the selection", async () => {
    const onChange = vi.fn()
    render(<LensToggle options={NETWORK_LENSES} value="map" onChange={onChange} />)
    await userEvent.click(screen.getByRole("button", { name: "Map" }))
    expect(onChange).not.toHaveBeenCalled()
  })

  it("renders label-only options without an icon", () => {
    const { container } = render(
      <LensToggle options={REPORT_LENSES} value="read" onChange={() => {}} />,
    )
    expect(screen.getByRole("button", { name: "Read" })).toBeInTheDocument()
    expect(container.querySelector("svg")).toBeNull()
  })
})
