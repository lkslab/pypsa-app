/**
 * The status badge takes its tone from a Badge variant, not a className, so the
 * mapping is the thing worth pinning: a finished run reads green, a cancelled
 * one muted rather than red.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { RunStatusBadge } from "./run-status"

describe("RunStatusBadge", () => {
  it("renders COMPLETED in the success tone", () => {
    render(<RunStatusBadge status="COMPLETED" />)
    const badge = screen.getByText("Completed").closest("[data-slot=badge]")
    expect(badge).toHaveClass("text-success")
  })

  it("renders CANCELLED in the muted tone", () => {
    render(<RunStatusBadge status="CANCELLED" />)
    const badge = screen.getByText("Cancelled").closest("[data-slot=badge]")
    expect(badge).toHaveClass("text-muted-foreground")
    expect(badge).not.toHaveClass("text-destructive")
  })
})
