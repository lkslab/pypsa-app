import { act, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { MapHorizon } from "@/lib/api/client"
import type { Range } from "./time"
import { TimeStrip } from "./time-strip"

/** A 10-day hourly horizon, 240 positions (hours), starting at midnight UTC. */
const horizon: MapHorizon = {
  start: "2024-01-01T00:00:00.000Z",
  end: "2024-01-11T00:00:00.000Z",
  count: 240,
}

const wholeRange: Range = { start: 0, end: 240 }

describe("TimeStrip", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("renders nothing when horizon is null", () => {
    const { container } = render(
      <TimeStrip
        horizon={null}
        datetime
        step="D"
        range={wholeRange}
        onRange={vi.fn()}
        locked={false}
        loading={false}
      />,
    )
    expect(container.firstChild).toBeNull()
  })

  it("locked renders the hint and no slider", () => {
    render(
      <TimeStrip horizon={horizon} datetime step="D" range={wholeRange} onRange={vi.fn()} locked loading={false} />,
    )
    expect(screen.getByText("Time needs a solve. The Balance preset draws dispatch results.")).toBeInTheDocument()
    expect(screen.queryByRole("slider")).not.toBeInTheDocument()
  })

  it("locked with no horizon yet still renders the hint and no slider", () => {
    render(
      <TimeStrip horizon={null} datetime step="D" range={wholeRange} onRange={vi.fn()} locked loading={false} />,
    )
    expect(screen.getByText("Time needs a solve. The Balance preset draws dispatch results.")).toBeInTheDocument()
    expect(screen.queryByRole("slider")).not.toBeInTheDocument()
  })

  it("shows the labels for both ends and the step wording", () => {
    render(
      <TimeStrip
        horizon={horizon}
        datetime
        step="D"
        range={{ start: 0, end: 24 }}
        onRange={vi.fn()}
        locked={false}
        loading={false}
      />,
    )
    expect(screen.getByText(/1 Jan 2024, 00:00.*2 Jan 2024, 00:00/)).toBeInTheDocument()
    expect(screen.getByText("1 day")).toBeInTheDocument()
  })

  it("committing the slider calls onRange with a snapped range", async () => {
    const onRange = vi.fn()
    render(
      <TimeStrip
        horizon={horizon}
        datetime
        step="D"
        range={{ start: 0, end: 24 }}
        onRange={onRange}
        locked={false}
        loading={false}
      />,
    )
    const [, endThumb] = screen.getAllByRole("slider")
    endThumb.focus()
    await userEvent.keyboard("{ArrowRight}")

    expect(onRange).toHaveBeenCalledTimes(1)
    const arg = onRange.mock.calls[0][0] as Range
    expect(arg.start).toBe(0)
    expect(arg.end % 24).toBe(0)
    expect(arg.end).toBeGreaterThan(24)
  })

  it("play advances the range once per tick and pause stops it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const onRange = vi.fn()
    render(
      <TimeStrip
        horizon={horizon}
        datetime
        step="D"
        range={{ start: 0, end: 24 }}
        onRange={onRange}
        locked={false}
        loading={false}
      />,
    )

    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(screen.getByRole("button", { name: "Play" }))

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    expect(onRange).toHaveBeenCalledTimes(1)
    expect(onRange).toHaveBeenCalledWith({ start: 24, end: 48 })

    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTime })
      .click(screen.getByRole("button", { name: "Pause" }))

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(onRange).toHaveBeenCalledTimes(1)
  })
})
