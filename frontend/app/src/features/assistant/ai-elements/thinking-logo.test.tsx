import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ThinkingLogo } from "./thinking-logo"

const roller = () => screen.getByRole("status", { name: "Thinking" }).lastElementChild!
const turned = () => roller().firstElementChild as HTMLElement

describe("ThinkingLogo", () => {
  it("keeps the dots of the logo showing while it rolls", () => {
    render(<ThinkingLogo thinking />)

    expect(document.querySelector('[data-slot="logo-dots"]')).not.toHaveClass("opacity-0")
  })

  it("carries each completed step's 120 deg into the next loop", () => {
    render(<ThinkingLogo thinking />)
    fireEvent.animationEnd(roller())
    expect(turned().style.transform).toBe("rotate(0deg)")

    fireEvent.animationIteration(roller())
    fireEvent.animationIteration(roller())
    expect(turned().style.transform).toBe("rotate(240deg)")
  })

  it("rolls on until a landing brings the logo back to its own pose", () => {
    const { rerender } = render(<ThinkingLogo thinking />)
    fireEvent.animationEnd(roller())
    fireEvent.animationIteration(roller())
    rerender(<ThinkingLogo thinking={false} />)

    // Two steps done, landing now would rest at 120 deg, so two more steps first.
    fireEvent.animationIteration(roller())
    expect(roller().className).toContain("animate-thinking-loop")
    fireEvent.animationIteration(roller())
    expect(roller().className).toContain("animate-thinking-loop")
    fireEvent.animationIteration(roller())
    expect(roller().className).toContain("animate-thinking-landing")
    expect(turned().style.transform).toBe("rotate(120deg)")

    fireEvent.animationEnd(roller())
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("takes one step before landing when the turn ends during the enter", () => {
    const { rerender } = render(<ThinkingLogo thinking />)
    rerender(<ThinkingLogo thinking={false} />)

    fireEvent.animationEnd(roller())
    expect(roller().className).toContain("animate-thinking-loop")
    fireEvent.animationIteration(roller())
    expect(roller().className).toContain("animate-thinking-landing")
  })
})
