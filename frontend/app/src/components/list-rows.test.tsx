/**
 * The shared list primitives every dock tool builds on. These are the pieces a
 * renamed prop would silently break — the handler stops firing, the section
 * stops collapsing — with nothing for tsc to catch.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useToolChromeStore } from "@/stores/tool-chrome"
import { Empty, ErrorState, InfoRow, Row, Section } from "./list-rows"

beforeEach(() => {
  useToolChromeStore.setState({ collapsed: {} })
})

describe("Section", () => {
  it("shows its children and reports itself expanded", () => {
    render(
      <Section id="outline" title="Outline">
        <div>contents</div>
      </Section>,
    )
    expect(screen.getByText("contents")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /outline/i })).toHaveAttribute("aria-expanded", "true")
  })

  it("collapses on click and remembers it per section id", async () => {
    render(
      <Section id="outline" title="Outline">
        <div>contents</div>
      </Section>,
    )
    await userEvent.click(screen.getByRole("button", { name: /outline/i }))

    expect(screen.queryByText("contents")).not.toBeInTheDocument()
    expect(useToolChromeStore.getState().collapsed.outline).toBe(true)
  })

  it("starts collapsed when the store says so", () => {
    useToolChromeStore.setState({ collapsed: { outline: true } })
    render(
      <Section id="outline" title="Outline">
        <div>contents</div>
      </Section>,
    )
    expect(screen.queryByText("contents")).not.toBeInTheDocument()
  })
})

describe("Row", () => {
  it("renders label, icon and trailing content", () => {
    render(<Row label="Bus" icon={<span>ico</span>} trailing={<span>12</span>} />)
    expect(screen.getByText("Bus")).toBeInTheDocument()
    expect(screen.getByText("ico")).toBeInTheDocument()
    expect(screen.getByText("12")).toBeInTheDocument()
  })

  it("calls onClick", async () => {
    const onClick = vi.fn()
    render(<Row label="Bus" onClick={onClick} />)
    await userEvent.click(screen.getByRole("button"))
    expect(onClick).toHaveBeenCalledOnce()
  })

  it("calls onDoubleClick as well as onClick", async () => {
    const onDoubleClick = vi.fn()
    render(<Row label="Bus" onDoubleClick={onDoubleClick} />)
    await userEvent.dblClick(screen.getByRole("button"))
    expect(onDoubleClick).toHaveBeenCalledOnce()
  })

  it("marks the active row differently from an inactive one", () => {
    const { rerender } = render(<Row label="Bus" />)
    const inactive = screen.getByRole("button").className
    rerender(<Row label="Bus" active />)
    expect(screen.getByRole("button").className).not.toBe(inactive)
  })
})

describe("ErrorState", () => {
  it("shows the message of a thrown Error", () => {
    render(<ErrorState error={new Error("backend is down")} />)
    expect(screen.getByText(/backend is down/)).toBeInTheDocument()
  })

  it("does not read as an empty list", () => {
    render(<ErrorState error={new Error("boom")} />)
    expect(screen.getByText(/could not load/i)).toBeInTheDocument()
  })

  it("stringifies a thrown non-Error", () => {
    render(<ErrorState error="just a string" />)
    expect(screen.getByText(/just a string/)).toBeInTheDocument()
  })
})

describe("Empty and InfoRow", () => {
  it("renders the empty message", () => {
    render(<Empty>No networks yet.</Empty>)
    expect(screen.getByText("No networks yet.")).toBeInTheDocument()
  })

  it("shows a label with its value, titled for truncation", () => {
    render(<InfoRow label="Snapshots" value="8760" />)
    expect(screen.getByText("Snapshots")).toBeInTheDocument()
    expect(screen.getByText("8760")).toHaveAttribute("title", "8760")
  })
})
