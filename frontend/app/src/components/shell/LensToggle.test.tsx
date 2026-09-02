/**
 * The shared detail-view lens toggle, a segmented control switching between peer
 * lenses of one entity. These tests pin the option rendering, the selected state,
 * change on click and the icon-optional case.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { FileText, GitCompareArrows } from "lucide-react"
import { describe, expect, it, vi } from "vitest"
import { LensToggle, type LensOption } from "./LensToggle"

const CHANGES_LENSES: LensOption<"summary" | "diff">[] = [
  { id: "summary", label: "Summary", icon: FileText },
  { id: "diff", label: "Diff", icon: GitCompareArrows },
]

const REPORT_LENSES: LensOption<"read" | "live" | "source">[] = [
  { id: "read", label: "Read" },
  { id: "live", label: "Live" },
  { id: "source", label: "Source" },
]

describe("LensToggle", () => {
  it("renders one button per option with its label", () => {
    render(<LensToggle options={CHANGES_LENSES} value="summary" onChange={() => {}} />)
    expect(screen.getByRole("button", { name: "Summary" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Diff" })).toBeInTheDocument()
  })

  it("marks the value item as selected", () => {
    render(<LensToggle options={CHANGES_LENSES} value="diff" onChange={() => {}} />)
    expect(screen.getByRole("button", { name: "Diff" })).toHaveAttribute("data-pressed")
    expect(screen.getByRole("button", { name: "Summary" })).not.toHaveAttribute("data-pressed")
  })

  it("fires onChange with the id when a non-active item is clicked", async () => {
    const onChange = vi.fn()
    render(<LensToggle options={CHANGES_LENSES} value="summary" onChange={onChange} />)
    await userEvent.click(screen.getByRole("button", { name: "Diff" }))
    expect(onChange).toHaveBeenCalledWith("diff")
  })

  it("ignores a change that would clear the selection", async () => {
    const onChange = vi.fn()
    render(<LensToggle options={CHANGES_LENSES} value="summary" onChange={onChange} />)
    await userEvent.click(screen.getByRole("button", { name: "Summary" }))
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
