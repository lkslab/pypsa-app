import { act, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { ThinkingLogo } from "./ThinkingLogo"

const pulse = () => document.querySelector('[data-slot="thinking-pulse"]')
const spinner = () => document.querySelector('[data-slot="thinking-logo"]')!

describe("ThinkingLogo", () => {
  afterEach(() => vi.unstubAllGlobals())

  it("pulses all three dots while thinking", () => {
    render(<ThinkingLogo thinking />)

    expect(screen.getByRole("status", { name: "Thinking" })).toBeInTheDocument()
    expect(pulse()!.querySelectorAll("circle")).toHaveLength(3)
    expect(spinner()).not.toHaveClass("animate-logo-spin")
    expect(spinner()).not.toHaveAttribute("style")
    expect(pulse()!.querySelectorAll("circle")[1]).not.toHaveAttribute("style")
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

  it("rests instead of spinning when the turn ends under reduced motion", () => {
    const listeners: (() => void)[] = []
    let reduce = true
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: reduce && query === "(prefers-reduced-motion: reduce)",
      media: query,
      addEventListener: (_: string, cb: () => void) => listeners.push(cb),
      removeEventListener: () => {},
    }))
    const { rerender } = render(<ThinkingLogo thinking />)
    rerender(<ThinkingLogo thinking={false} />)

    // Motion coming back later must not replay the long-finished spin.
    reduce = false
    act(() => listeners.forEach((notify) => notify()))
    expect(spinner()).not.toHaveClass("animate-logo-spin")
  })

  it("pulses again when thinking resumes mid-turn", () => {
    const { rerender } = render(<ThinkingLogo thinking />)
    rerender(<ThinkingLogo thinking={false} />)
    rerender(<ThinkingLogo thinking />)

    expect(spinner()).not.toHaveClass("animate-logo-spin")
    expect(pulse()).toHaveClass("opacity-100")
  })
})
