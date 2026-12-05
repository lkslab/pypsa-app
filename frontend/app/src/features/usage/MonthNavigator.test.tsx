import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { MonthNavigator } from "./MonthNavigator"
import { currentUtcMonth } from "./month"

afterEach(() => vi.useRealTimers())

function pinNow() {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-05T10:00:00Z") })
}

describe("MonthNavigator", () => {
  it("reads the current UTC month", () => {
    pinNow()
    expect(currentUtcMonth()).toBe("2026-12")
  })

  it("labels the month and disables Next on the current month", () => {
    pinNow()
    render(<MonthNavigator month="2026-12" firstMonth="2026-01" onChange={() => {}} />)
    expect(screen.getByText("December 2026")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Next month" })).toBeDisabled()
    expect(screen.getByRole("button", { name: "Previous month" })).toBeEnabled()
  })

  it("steps back and forward across a year boundary", async () => {
    pinNow()
    const onChange = vi.fn()
    const { rerender } = render(
      <MonthNavigator month="2026-01" firstMonth="2025-01" onChange={onChange} />,
    )
    await userEvent.click(screen.getByRole("button", { name: "Previous month" }))
    expect(onChange).toHaveBeenLastCalledWith("2025-12")
    rerender(<MonthNavigator month="2025-12" firstMonth="2025-01" onChange={onChange} />)
    await userEvent.click(screen.getByRole("button", { name: "Next month" }))
    expect(onChange).toHaveBeenLastCalledWith("2026-01")
  })

  it("disables Previous at the first month with data", () => {
    pinNow()
    render(<MonthNavigator month="2026-03" firstMonth="2026-03" onChange={() => {}} />)
    expect(screen.getByRole("button", { name: "Previous month" })).toBeDisabled()
    expect(screen.getByRole("button", { name: "Next month" })).toBeEnabled()
  })

  it("bounds Previous at the current month when there is no data", () => {
    pinNow()
    render(<MonthNavigator month="2026-12" firstMonth={null} onChange={() => {}} />)
    expect(screen.getByRole("button", { name: "Previous month" })).toBeDisabled()
  })

  it("renders the total", () => {
    pinNow()
    render(
      <MonthNavigator month="2026-12" firstMonth={null} onChange={() => {}} total="3.20 EUR" />,
    )
    expect(screen.getByText("3.20 EUR")).toBeInTheDocument()
  })
})
