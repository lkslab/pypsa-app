/** The duration chip: ticking while live, frozen once terminal. */
import { act, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { setup, installRunPageLifecycle } from "../RunPage.test.fixtures"

installRunPageLifecycle()

describe("RunPage duration chip", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("ticks the elapsed time while the run is running", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T00:00:30Z"))
    // Forced onto Overview, since a live run otherwise defaults to Logs, and the
    // chip under test lives in Overview's meta line.
    setup({ runOverrides: { started_at: "2026-01-01T00:00:00Z" }, state: { section: "overview" } })

    // RunMetaLine's chip and the Overview Duration tile both read it.
    expect(await screen.findAllByText("30s")).not.toHaveLength(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(await screen.findAllByText("35s")).not.toHaveLength(0)
  })

  it("freezes at started to completed once terminal", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T05:00:00Z"))
    setup({
      runOverrides: {
        status: "COMPLETED",
        started_at: "2026-01-01T00:00:00Z",
        completed_at: "2026-01-01T01:12:00Z",
      },
    })

    // RunMetaLine's chip and the Overview Duration tile both read it, so more
    // than one match is expected here.
    expect(await screen.findAllByText("1h 12m")).not.toHaveLength(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    // A finished run does not keep counting against the wall clock.
    expect(screen.getAllByText("1h 12m")).not.toHaveLength(0)
  })
})
