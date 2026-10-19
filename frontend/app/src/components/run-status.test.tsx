/** Run status picks the Badge tone, so a cancelled run reads muted, not red. */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { RunStatusBadge, RunStatusDot } from "./run-status"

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

describe("RunStatusDot", () => {
  it("tints a cancelling run like Cancelled and keeps the spinner, labelled Cancelling", () => {
    render(<RunStatusDot status="RUNNING" cancelling />)
    const dot = screen.getByRole("img", { name: "Cancelling" })
    expect(dot).toHaveClass("animate-spin", "text-muted-foreground")
    expect(dot).not.toHaveClass("text-info")
  })

  it("keeps the info tint for a plain running run", () => {
    render(<RunStatusDot status="RUNNING" />)
    expect(screen.getByRole("img", { name: "Running" })).toHaveClass("text-info")
  })

  it("ignores cancelling on a terminal run", () => {
    render(<RunStatusDot status="COMPLETED" cancelling />)
    expect(screen.getByRole("img", { name: "Completed" })).toHaveClass("text-success")
  })
})
