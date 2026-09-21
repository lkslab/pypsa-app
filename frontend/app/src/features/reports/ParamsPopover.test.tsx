/**
 * `ParamsPopover`'s own behaviour, isolated from any node view — pure props
 * in, so plain render tests suffice (same seam as `MoreEditor`).
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { PlotKindInfo } from "@/lib/api/client"
import { ParamsPopover } from "./ParamsPopover"

const KIND: PlotKindInfo = {
  name: "capacity",
  title: "Capacity",
  needs_results: true,
  chart_types: ["bar", "horizontal_bar"],
  default_chart: "bar",
  params: [
    { name: "bus_carrier", type: "string", default: null, required: false, role: "bus_carrier", choices: null },
    { name: "group_by", type: "enum", default: "carrier", required: false, role: null, choices: ["carrier", "bus"] },
    { name: "split", type: "boolean", default: false, required: false, role: null, choices: null },
    { name: "top_n", type: "number", default: 10, required: false, role: null, choices: null },
    // Deliberately narrower than the kind's own chart_types, to pin that the
    // chart field's choices come from chart_types, not from this list.
    { name: "chart", type: "enum", default: "bar", required: false, role: "chart", choices: ["bar"] },
  ],
  frame_defaults: { title: "Capacity", subtitle: null, unit: "MW" },
}

async function open() {
  await userEvent.click(screen.getByRole("button", { name: "Parameters" }))
}

describe("ParamsPopover", () => {
  it("generates one field per discovery param, with defaults filled", async () => {
    render(<ParamsPopover kind={KIND} values={{}} onChange={vi.fn()} />)
    await open()

    expect(screen.getByLabelText("bus_carrier")).toHaveValue("")
    expect(screen.getByRole("combobox", { name: "group_by" })).toHaveTextContent("carrier")
    expect(screen.getByRole("switch", { name: "split" })).not.toBeChecked()
    expect(screen.getByLabelText("top_n")).toHaveValue(10)
    expect(screen.getByRole("combobox", { name: "chart" })).toHaveTextContent("bar")
  })

  it("fills a field from the directive's own override instead of the default", async () => {
    render(<ParamsPopover kind={KIND} values={{ bus_carrier: "AC", top_n: "5" }} onChange={vi.fn()} />)
    await open()

    expect(screen.getByLabelText("bus_carrier")).toHaveValue("AC")
    expect(screen.getByLabelText("top_n")).toHaveValue(5)
  })

  it("draws the chart field's choices from the kind's own chart_types, not the field's own choices", async () => {
    render(<ParamsPopover kind={KIND} values={{}} onChange={vi.fn()} />)
    await open()

    await userEvent.click(screen.getByRole("combobox", { name: "chart" }))
    expect(await screen.findByRole("option", { name: "bar" })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: "horizontal_bar" })).toBeInTheDocument()
  })

  it("changing a string param fires onChange with the new value and keeps the popover open", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{}} onChange={onChange} />)
    await open()

    await userEvent.type(screen.getByLabelText("bus_carrier"), "A")
    expect(onChange).toHaveBeenCalledWith("bus_carrier", "A")
    expect(screen.getByLabelText("bus_carrier")).toBeInTheDocument()
  })

  it("changing an enum param fires onChange with the picked value and keeps the popover open", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{}} onChange={onChange} />)
    await open()

    await userEvent.click(screen.getByRole("combobox", { name: "group_by" }))
    await userEvent.click(await screen.findByRole("option", { name: "bus" }))

    expect(onChange).toHaveBeenCalledWith("group_by", "bus")
    expect(screen.getByRole("combobox", { name: "group_by" })).toBeInTheDocument()
  })

  it("changing a boolean param fires onChange with the flipped value and keeps the popover open", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{}} onChange={onChange} />)
    await open()

    await userEvent.click(screen.getByRole("switch", { name: "split" }))

    expect(onChange).toHaveBeenCalledWith("split", "true")
    expect(screen.getByRole("switch", { name: "split" })).toBeInTheDocument()
  })

  it("stays open on an outside press and only closes from its own X or the trigger", async () => {
    render(<ParamsPopover kind={KIND} values={{}} onChange={vi.fn()} />)
    await open()
    expect(screen.getByText("Parameters")).toBeInTheDocument()

    await userEvent.click(document.body)
    expect(screen.getByText("Parameters")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByLabelText("bus_carrier")).not.toBeInTheDocument())
  })
})
