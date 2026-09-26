/**
 * LogViewer: the truncation notice. The rest of the viewer (toolbar, filter,
 * autoscroll) is exercised indirectly through RunPage.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { LogViewer } from "./LogViewer"

let sseState = { lines: [] as string[], status: "open" as const, dropped: 0, reconnect: vi.fn() }

vi.mock("@/lib/api/sse", () => ({
  useEventSource: () => sseState,
}))

describe("LogViewer truncation notice", () => {
  it("shows the notice when lines were dropped", () => {
    sseState = { lines: ["a"], status: "open", dropped: 120, reconnect: vi.fn() }
    render(<LogViewer runId="r1" />)

    expect(screen.getByText(/120 earlier lines dropped from this view/)).toBeInTheDocument()
  })

  it("shows no notice when nothing was dropped", () => {
    sseState = { lines: ["a"], status: "open", dropped: 0, reconnect: vi.fn() }
    render(<LogViewer runId="r1" />)

    expect(screen.queryByText(/dropped/)).not.toBeInTheDocument()
  })
})
