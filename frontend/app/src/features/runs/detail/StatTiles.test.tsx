import { act, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { RUN } from "@/test/query-harness"
import { StatTiles } from "./StatTiles"

describe("StatTiles duration tile", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("ticks the elapsed time while the run is live", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T00:00:30Z"))
    render(
      <StatTiles
        run={{ ...RUN, status: "RUNNING", started_at: "2026-01-01T00:00:00Z" }}
        jobs={undefined}
      />,
    )

    expect(await screen.findByText("30s")).toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(await screen.findByText("35s")).toBeInTheDocument()
  })

  it("freezes at started to completed once terminal", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T05:00:00Z"))
    render(
      <StatTiles
        run={{
          ...RUN,
          status: "COMPLETED",
          started_at: "2026-01-01T00:00:00Z",
          completed_at: "2026-01-01T01:12:00Z",
        }}
        jobs={undefined}
      />,
    )

    expect(await screen.findByText("1h 12m")).toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(screen.getByText("1h 12m")).toBeInTheDocument()
  })
})

describe("StatTiles cost tile", () => {
  const priced = {
    ...RUN,
    status: "COMPLETED" as const,
    cost: { amount: 1_250_000, currency: "EUR", unpriced: [] },
    core_seconds: 7200,
  }

  it("shows the cost with core-hours and backend as context", () => {
    render(<StatTiles run={priced} jobs={undefined} />)
    expect(screen.getByText("Cost")).toBeInTheDocument()
    expect(screen.getByText("1.25 EUR")).toBeInTheDocument()
    expect(screen.getByText("2.0 core-h · local")).toBeInTheDocument()
  })

  it("keeps the hero on one line and sizes columns by pane width", () => {
    const { container } = render(<StatTiles run={priced} jobs={undefined} />)
    expect(screen.getByText("1.25 EUR")).toHaveClass("whitespace-nowrap")
    expect(container.firstElementChild).toHaveClass("@container")
  })

  it("drops core-hours when core_seconds is null", () => {
    render(<StatTiles run={{ ...priced, core_seconds: null }} jobs={undefined} />)
    expect(screen.getByText("local")).toBeInTheDocument()
  })

  it("is absent at amount 0", () => {
    render(<StatTiles run={RUN} jobs={undefined} />)
    expect(screen.queryByText("Cost")).not.toBeInTheDocument()
  })
})
