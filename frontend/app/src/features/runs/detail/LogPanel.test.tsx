/**
 * LogPanel: header counts and links, Copy of the shown lines, the close button
 * and the error styling.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { TaggedLine } from "./timeline-model"
import { LogPanel } from "./LogPanel"

const writeText = vi.fn().mockResolvedValue(undefined)

beforeEach(() => {
  writeText.mockClear()
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true })
})

const LINES: TaggedLine[] = [
  { n: 4, text: "rule solve:", job: 7, error: false },
  { n: 5, text: "Error in rule solve:", job: 7, error: true },
]

const panel = (over: Partial<Parameters<typeof LogPanel>[0]> = {}) => (
  <LogPanel
    runId="r1"
    title="solve · year=2030"
    lines={LINES}
    total={120}
    live={false}
    dropped={0}
    streamLabel={null}
    onClose={() => {}}
    {...over}
  />
)

describe("LogPanel", () => {
  it("shows the title and the shown-of-total count", () => {
    render(panel())
    expect(screen.getByText("solve · year=2030")).toBeInTheDocument()
    expect(screen.getByText("2 of 120 lines")).toBeInTheDocument()
  })

  it("shows the stream state before the count and the dropped-lines notice", () => {
    render(panel({ streamLabel: "cancelling", dropped: 1200 }))
    expect(screen.getByText("cancelling · 2 of 120 lines")).toBeInTheDocument()
    expect(screen.getByText(/1,200 earlier lines dropped/)).toBeInTheDocument()
  })

  it("links the job's own log only when a path is given", () => {
    const { rerender } = render(panel())
    expect(screen.queryByRole("link", { name: /open job log/i })).toBeNull()
    rerender(panel({ jobLogPath: "logs/solve.log" }))
    expect(screen.getByRole("link", { name: /open job log/i })).toHaveAttribute(
      "href",
      "/api/v1/runs/r1/outputs/logs/solve.log?format=text",
    )
  })

  it("downloads the full log through the text format", () => {
    render(panel())
    expect(screen.getByRole("link", { name: /download/i })).toHaveAttribute(
      "href",
      "/api/v1/runs/r1/logs?format=text",
    )
  })

  it("copies the shown lines and nothing else", async () => {
    render(panel())
    await userEvent.click(screen.getByRole("button", { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith("rule solve:\nError in rule solve:")
  })

  it("calls onClose from the close button", async () => {
    const onClose = vi.fn()
    render(panel({ onClose }))
    await userEvent.click(screen.getByRole("button", { name: "Close log" }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it("styles error lines as errors and leaves others plain", () => {
    render(panel())
    expect(screen.getByText("Error in rule solve:")).toHaveClass("text-destructive")
    expect(screen.getByText("rule solve:")).not.toHaveClass("text-destructive")
  })

  it("says so when there is nothing to show", () => {
    const { rerender } = render(panel({ lines: [], total: 0 }))
    expect(screen.getByText("No log output yet.")).toBeInTheDocument()
    rerender(panel({ lines: [], total: 50 }))
    expect(screen.getByText("No lines for this scope.")).toBeInTheDocument()
  })
})
