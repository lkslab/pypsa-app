import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ThinkingLogo } from "./thinking-logo"

const pulse = () => document.querySelector('[data-slot="thinking-pulse"]')
const spinner = () => document.querySelector('[data-slot="thinking-logo"]')!

describe("ThinkingLogo", () => {
  it("pulses all three dots while thinking", () => {
    render(<ThinkingLogo thinking />)

    expect(screen.getByRole("status", { name: "Thinking" })).toBeInTheDocument()
    expect(pulse()!.querySelectorAll("circle")).toHaveLength(3)
    expect(spinner()).not.toHaveClass("animate-logo-spin")
  })

  it("mounts a finished reply at rest", () => {
    render(<ThinkingLogo thinking={false} />)

    expect(pulse()).toBeNull()
    expect(spinner()).not.toHaveClass("animate-logo-spin")
  })

  it("turns once as the answer starts, then rests", () => {
    const { rerender } = render(<ThinkingLogo thinking />)
    rerender(<ThinkingLogo thinking={false} />)

    expect(screen.queryByRole("status")).toBeNull()
    expect(spinner()).toHaveClass("animate-logo-spin")
    expect(pulse()).toHaveClass("opacity-0")

    // A dot's own animation event bubbling up does not end the turn early.
    fireEvent.animationEnd(pulse()!.querySelector("circle")!)
    expect(spinner()).toHaveClass("animate-logo-spin")

    fireEvent.animationEnd(spinner())
    expect(spinner()).not.toHaveClass("animate-logo-spin")
    expect(pulse()).toBeNull()
  })

  it("pulses again when thinking resumes mid-turn", () => {
    const { rerender } = render(<ThinkingLogo thinking />)
    rerender(<ThinkingLogo thinking={false} />)
    rerender(<ThinkingLogo thinking />)

    expect(spinner()).not.toHaveClass("animate-logo-spin")
    expect(pulse()).toHaveClass("opacity-100")
  })
})
