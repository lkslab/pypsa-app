import { useState } from "react"
import { act, fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { Axis, TimeSelection } from "./time"
import { PLAY_INTERVAL_MS, TimeStrip } from "./time-strip"

/** A controlled wrapper mirroring how MapView actually wires the strip
 * (`value={live} onChange={setLive}`) - `TimeStrip` alone with a fixed
 * `value` prop can't exercise a fix whose effect depends on the new value
 * flowing back down within the same render pass. */
function ControlledTimeStrip({
  initial,
  onChangeSpy,
  onCommitSpy,
}: {
  initial: TimeSelection
  onChangeSpy: (sel: TimeSelection) => void
  onCommitSpy: (sel: TimeSelection) => void
}) {
  const [value, setValue] = useState(initial)
  return (
    <TimeStrip
      axis={axis}
      value={value}
      onChange={(sel) => {
        setValue(sel)
        onChangeSpy(sel)
      }}
      onCommit={onCommitSpy}
      locked={false}
    />
  )
}

const HOUR = 60 * 60 * 1000
const DAY = 24 * HOUR
const START = Date.parse("2024-01-01T00:00:00.000Z")

/** A 10-day hourly horizon, 240 snapshots - `D` yields exactly 10 buckets. */
const axis: Axis = {
  datetime: true,
  snapshots: Array.from({ length: 240 }, (_, i) => START + i * HOUR),
  start: START,
  end: START + 10 * DAY,
}

/** 400 hourly snapshots - dense enough that the raw `snapshot` axis bands at the 600px fallback width. */
const denseAxis: Axis = {
  datetime: true,
  snapshots: Array.from({ length: 400 }, (_, i) => START + i * HOUR),
  start: START,
  end: START + 400 * HOUR,
}

describe("TimeStrip", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("locked renders the hint and no slider, even with axis null", () => {
    render(
      <TimeStrip axis={null} value={{ step: "D", index: 0 }} onChange={vi.fn()} onCommit={vi.fn()} locked />,
    )
    expect(screen.getByText("Time needs a solve. The chosen source draws dispatch results.")).toBeInTheDocument()
    expect(screen.queryByRole("slider")).not.toBeInTheDocument()
  })

  it("renders nothing when axis is null and not locked", () => {
    const { container } = render(
      <TimeStrip
        axis={null}
        value={{ step: "D", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        locked={false}
      />,
    )
    expect(container.firstChild).toBeNull()
  })

  it("measures the track width once the container mounts, not just at the initial (axis-null) render", () => {
    const original = Object.getOwnPropertyDescriptor(Element.prototype, "clientWidth")!
    Object.defineProperty(Element.prototype, "clientWidth", { configurable: true, get: () => 240 })
    try {
      const { container, rerender } = render(
        <TimeStrip axis={null} value={{ step: "D", index: 0 }} onChange={vi.fn()} onCommit={vi.fn()} locked={false} />,
      )
      rerender(
        <TimeStrip axis={axis} value={{ step: "D", index: 0 }} onChange={vi.fn()} onCommit={vi.fn()} locked={false} />,
      )
      expect(container.querySelector('[data-slot="time-track"]')?.getAttribute("width")).toBe("240")
    } finally {
      Object.defineProperty(Element.prototype, "clientWidth", original)
    }
  })

  it("resolution toggle to Day emits onChange and onCommit with step D index 0", async () => {
    const onChange = vi.fn()
    const onCommit = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "all", index: 0 }}
        onChange={onChange}
        onCommit={onCommit}
        locked={false}
      />,
    )
    await userEvent.click(screen.getByRole("button", { name: "Day" }))
    const expected: TimeSelection = { step: "D", index: 0 }
    expect(onChange).toHaveBeenCalledWith(expected)
    expect(onCommit).toHaveBeenCalledWith(expected)
  })

  it("a sparse 10-bucket axis renders one bucket tick per bucket at the 600px fallback width", () => {
    const { container } = render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        locked={false}
      />,
    )
    expect(container.querySelectorAll('[data-tick="bucket"]')).toHaveLength(10)
  })

  it("a dense 400-snapshot axis renders a snapshot density band instead of individual ticks", () => {
    const { container } = render(
      <TimeStrip
        axis={denseAxis}
        value={{ step: "snapshot", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        locked={false}
      />,
    )
    expect(container.querySelector('[data-band="snapshot"]')).not.toBeNull()
  })

  it("shows the bucket label and position for the selection", () => {
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 3 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        locked={false}
      />,
    )
    expect(screen.getByText("4 Jan 2024")).toBeInTheDocument()
    expect(screen.getByText("4 / 10")).toBeInTheDocument()
  })

  it("hides the position readout at all", () => {
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "all", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        locked={false}
      />,
    )
    expect(screen.queryByText(/^1 \/ /)).not.toBeInTheDocument()
  })

  it("arrow right on the slider emits onChange with index + 1 and onCommit on key release", async () => {
    const onChange = vi.fn()
    const onCommit = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 3 }}
        onChange={onChange}
        onCommit={onCommit}
        locked={false}
      />,
    )
    const input = screen.getByRole("slider")
    input.focus()
    await userEvent.keyboard("{ArrowRight}")

    expect(onChange).toHaveBeenCalledWith({ step: "D", index: 4 })
    expect(onCommit).toHaveBeenCalledWith({ step: "D", index: 4 })
  })

  it("releasing a non-arrow key on the slider does not commit", () => {
    const onChange = vi.fn()
    const onCommit = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 3 }}
        onChange={onChange}
        onCommit={onCommit}
        locked={false}
      />,
    )
    const input = screen.getByRole("slider")
    input.focus()
    // A Tab landing focus on the slider fires a keyup too - it must not
    // commit a selection nobody actually chose.
    fireEvent.keyUp(input, { key: "Tab" })

    expect(onCommit).not.toHaveBeenCalled()
  })

  it("play is disabled at all", () => {
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "all", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        locked={false}
      />,
    )
    expect(screen.getByRole("button", { name: "Play" })).toBeDisabled()
  })

  it("play ticks onChange once per interval, stops at the last bucket and commits once there", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const onChange = vi.fn()
    const onCommit = vi.fn()
    // 10 D-buckets, starting one before the last - a single tick lands on the last bucket.
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 8 }}
        onChange={onChange}
        onCommit={onCommit}
        locked={false}
      />,
    )

    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(screen.getByRole("button", { name: "Play" }))

    await act(async () => {
      await vi.advanceTimersByTimeAsync(PLAY_INTERVAL_MS)
    })

    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith({ step: "D", index: 9 })
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit).toHaveBeenCalledWith({ step: "D", index: 9 })

    // Play stopped itself on reaching the last bucket - no further ticks.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PLAY_INTERVAL_MS * 2)
    })
    expect(onChange).toHaveBeenCalledTimes(1)
  })

  it("play at the last bucket wraps to the first and keeps ticking", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const onChange = vi.fn()
    const onCommit = vi.fn()
    // Controlled like MapView actually wires it - the wrap's own `onChange`
    // call must flow back into `value` before the interval's own next tick.
    render(
      <ControlledTimeStrip initial={{ step: "D", index: 9 }} onChangeSpy={onChange} onCommitSpy={onCommit} />,
    )

    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(screen.getByRole("button", { name: "Play" }))

    // Wraps to the first bucket right away, instead of ticking once and
    // immediately stopping back where it started.
    expect(onChange).toHaveBeenCalledWith({ step: "D", index: 0 })
    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(PLAY_INTERVAL_MS)
    })

    expect(onChange).toHaveBeenCalledWith({ step: "D", index: 1 })
    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled()
  })

  it("play stays enabled and ticking when the strip re-renders with new props mid-play", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const onChange = vi.fn()
    const onCommit = vi.fn()
    const { rerender } = render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 0 }}
        onChange={onChange}
        onCommit={onCommit}
        locked={false}
      />,
    )

    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(screen.getByRole("button", { name: "Play" }))

    // A fresh callback identity and an equal-but-new value object, as a real
    // re-render from a parent passes - the interval must survive this.
    rerender(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 0 }}
        onChange={(sel) => onChange(sel)}
        onCommit={(sel) => onCommit(sel)}
        locked={false}
      />,
    )

    await act(async () => {
      await vi.advanceTimersByTimeAsync(PLAY_INTERVAL_MS)
    })

    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled()
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith({ step: "D", index: 1 })
  })
})
