/**
 * `ParamsPopover`'s own behaviour, isolated from any node view — pure props
 * in, so plain render tests suffice (same seam as `MoreEditor`).
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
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
    // An optional enum with a genuinely absent default, e.g. `step` — needs
    // a way back to "unset" once something else has been picked.
    { name: "step", type: "enum", default: null, required: false, role: "step", choices: ["h", "D", "W"] },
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
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={vi.fn()} />)
    await open()

    // A boolean/enum control has no separate ghost state — its value itself
    // resolves the default. A text/number field with no override stays
    // genuinely blank; its default only ghosts as a placeholder (see below).
    expect(screen.getByLabelText("bus_carrier")).toHaveValue("")
    expect(screen.getByRole("combobox", { name: "group_by" })).toHaveTextContent("carrier")
    expect(screen.getByRole("switch", { name: "split" })).not.toBeChecked()
    expect(screen.getByLabelText("top_n")).toHaveValue(null)
    expect(screen.getByLabelText("top_n")).toHaveAttribute("placeholder", "10")
    expect(screen.getByRole("combobox", { name: "chart" })).toHaveTextContent("bar")
  })

  it("fills a field from the directive's own override instead of the default", async () => {
    render(
      <ParamsPopover
        kind={KIND}
        values={{ bus_carrier: "AC", top_n: "5" }}
        effectiveChart={null}
        onChange={vi.fn()}
      />,
    )
    await open()

    expect(screen.getByLabelText("bus_carrier")).toHaveValue("AC")
    expect(screen.getByLabelText("top_n")).toHaveValue(5)
  })

  it("clearing a default-backed param leaves the input blank, ghosting the default as a placeholder instead of snapping back to it", async () => {
    const onChange = vi.fn()
    const { rerender } = render(
      <ParamsPopover kind={KIND} values={{ top_n: "5" }} effectiveChart={null} onChange={onChange} />,
    )
    await open()

    const input = screen.getByLabelText("top_n")
    expect(input).toHaveValue(5)

    await userEvent.clear(input)
    fireEvent.blur(input)
    expect(onChange).toHaveBeenCalledWith("top_n", "")

    // The parent (`PlotNodeView`) drops a key on an empty commit — simulate
    // that adoption landing back as a prop, the same way a real edit would.
    rerender(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={onChange} />)

    const resynced = screen.getByLabelText("top_n")
    expect(resynced).toHaveValue(null)
    expect(resynced).toHaveAttribute("placeholder", "10")
    // Only the one commit fired — falling back to the default never itself
    // writes it back as a value.
    expect(onChange).toHaveBeenCalledTimes(1)
  })

  it("typing a real override on a default-backed param still commits on blur", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={onChange} />)
    await open()

    const input = screen.getByLabelText("top_n")
    await userEvent.type(input, "42")
    fireEvent.blur(input)

    expect(onChange).toHaveBeenCalledWith("top_n", "42")
  })

  it("draws the chart field's choices from the kind's own chart_types, not the field's own choices", async () => {
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={vi.fn()} />)
    await open()

    await userEvent.click(screen.getByRole("combobox", { name: "chart" }))
    expect(await screen.findByRole("option", { name: "bar" })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: "horizontal_bar" })).toBeInTheDocument()
  })

  it("shows the last render's actual chart, not the field's static default, when unset", async () => {
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart="horizontal_bar" onChange={vi.fn()} />)
    await open()

    expect(screen.getByRole("combobox", { name: "chart" })).toHaveTextContent("horizontal_bar")
  })

  it("an explicit chart override still beats the last render's actual chart", async () => {
    render(<ParamsPopover kind={KIND} values={{ chart: "bar" }} effectiveChart="horizontal_bar" onChange={vi.fn()} />)
    await open()

    expect(screen.getByRole("combobox", { name: "chart" })).toHaveTextContent("bar")
  })

  it("changing a string param commits on blur, not per keystroke, and keeps the popover open", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={onChange} />)
    await open()

    const input = screen.getByLabelText("bus_carrier")
    await userEvent.type(input, "AC")
    expect(onChange).not.toHaveBeenCalled()

    fireEvent.blur(input)
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith("bus_carrier", "AC")
    expect(screen.getByLabelText("bus_carrier")).toBeInTheDocument()
  })

  it("commits a string param on Enter", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={onChange} />)
    await open()

    const input = screen.getByLabelText("bus_carrier")
    await userEvent.type(input, "AC{Enter}")

    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith("bus_carrier", "AC")
  })

  it("does not commit on blur when the draft matches the resolved value", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{ bus_carrier: "AC" }} effectiveChart={null} onChange={onChange} />)
    await open()

    const input = screen.getByLabelText("bus_carrier")
    fireEvent.blur(input)
    expect(onChange).not.toHaveBeenCalled()
  })

  it("clearing a string param and blurring commits an empty value", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{ bus_carrier: "AC" }} effectiveChart={null} onChange={onChange} />)
    await open()

    const input = screen.getByLabelText("bus_carrier")
    await userEvent.clear(input)
    fireEvent.blur(input)

    expect(onChange).toHaveBeenCalledWith("bus_carrier", "")
  })

  it("changing an enum param fires onChange with the picked value and keeps the popover open", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={onChange} />)
    await open()

    await userEvent.click(screen.getByRole("combobox", { name: "group_by" }))
    await userEvent.click(await screen.findByRole("option", { name: "bus" }))

    expect(onChange).toHaveBeenCalledWith("group_by", "bus")
    expect(screen.getByRole("combobox", { name: "group_by" })).toBeInTheDocument()
  })

  it("changing a boolean param fires onChange with the flipped value and keeps the popover open", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={onChange} />)
    await open()

    await userEvent.click(screen.getByRole("switch", { name: "split" }))

    expect(onChange).toHaveBeenCalledWith("split", "true")
    expect(screen.getByRole("switch", { name: "split" })).toBeInTheDocument()
  })

  it("offers a leading Automatic choice for an optional enum with no default, and unsets on pick", async () => {
    const onChange = vi.fn()
    render(<ParamsPopover kind={KIND} values={{ step: "D" }} effectiveChart={null} onChange={onChange} />)
    await open()

    expect(screen.getByRole("combobox", { name: "step" })).toHaveTextContent("D")

    await userEvent.click(screen.getByRole("combobox", { name: "step" }))
    await userEvent.click(await screen.findByRole("option", { name: "Automatic" }))

    expect(onChange).toHaveBeenCalledWith("step", "")
  })

  it("shows Automatic itself once the param is unset", async () => {
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={vi.fn()} />)
    await open()

    expect(screen.getByRole("combobox", { name: "step" })).toHaveTextContent("Automatic")
  })

  it("offers no Automatic choice for an enum with a real default", async () => {
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={vi.fn()} />)
    await open()

    await userEvent.click(screen.getByRole("combobox", { name: "group_by" }))
    expect(screen.queryByRole("option", { name: "Automatic" })).not.toBeInTheDocument()
  })

  it("stays open on an outside press and only closes from its own X or the trigger", async () => {
    render(<ParamsPopover kind={KIND} values={{}} effectiveChart={null} onChange={vi.fn()} />)
    await open()
    expect(screen.getByText("Parameters")).toBeInTheDocument()

    await userEvent.click(document.body)
    expect(screen.getByText("Parameters")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByLabelText("bus_carrier")).not.toBeInTheDocument())
  })
})
