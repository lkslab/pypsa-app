/**
 * The shared list primitives the workspace's side panels build on. These are the
 * pieces a renamed prop would silently break, the handler simply stopping firing,
 * with nothing for tsc to catch.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { EmptyList, ErrorState, InfoRow, Row } from "./list-rows"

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

  it("activates on Enter and Space like a native button", async () => {
    const onClick = vi.fn()
    render(<Row label="Bus" onClick={onClick} />)
    screen.getByRole("button").focus()
    await userEvent.keyboard("{Enter}")
    await userEvent.keyboard(" ")
    expect(onClick).toHaveBeenCalledTimes(2)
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

describe("EmptyList and InfoRow", () => {
  it("renders the empty message", () => {
    render(<EmptyList>No networks yet.</EmptyList>)
    expect(screen.getByText("No networks yet.")).toBeInTheDocument()
  })

  it("shows a label with its value, titled for truncation", () => {
    render(<InfoRow label="Snapshots" value="8760" />)
    expect(screen.getByText("Snapshots")).toBeInTheDocument()
    expect(screen.getByText("8760")).toHaveAttribute("title", "8760")
  })
})
