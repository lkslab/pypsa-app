/**
 * CarrierChip and SelectionChip hold the only logic in the map chrome
 * components: which carrier is picked and whether a selection counter shows
 * at all. Both are pure presentational otherwise, so nothing else here is
 * worth a render test.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { MapGeoResponse } from "@/lib/api/client"
import { CarrierChip, SelectionChip } from "./chips"

const CARRIERS: MapGeoResponse["carriers"] = [
  { name: "AC", buses: 12, branches: 20 },
  { name: "H2", buses: 3, branches: 1 },
]

describe("CarrierChip", () => {
  it("lists every carrier with its bus and branch counts", async () => {
    const user = userEvent.setup()
    render(<CarrierChip carriers={CARRIERS} value="AC" onChange={vi.fn()} />)

    await user.click(screen.getByRole("button", { name: "AC" }))
    expect(await screen.findByRole("menuitem", { name: /AC.*12 buses.*20 branches/ })).toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: /H2.*3 buses.*1 branches/ })).toBeInTheDocument()
  })

  it("calls onChange with the picked carrier's name", async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<CarrierChip carriers={CARRIERS} value="AC" onChange={onChange} />)

    await user.click(screen.getByRole("button", { name: "AC" }))
    await user.click(await screen.findByRole("menuitem", { name: /H2/ }))
    expect(onChange).toHaveBeenCalledExactlyOnceWith("H2")
  })
})

describe("SelectionChip", () => {
  it("renders nothing when the count is 0", () => {
    const { container } = render(<SelectionChip count={0} onClear={vi.fn()} />)
    expect(container).toBeEmptyDOMElement()
  })

  it("shows the count when it is 3", () => {
    render(<SelectionChip count={3} onClear={vi.fn()} />)
    expect(screen.getByText("3 selected")).toBeInTheDocument()
  })

  it("calls onClear when Clear is clicked", async () => {
    const user = userEvent.setup()
    const onClear = vi.fn()
    render(<SelectionChip count={2} onClear={onClear} />)

    await user.click(screen.getByRole("button", { name: "Clear" }))
    expect(onClear).toHaveBeenCalledOnce()
  })
})
