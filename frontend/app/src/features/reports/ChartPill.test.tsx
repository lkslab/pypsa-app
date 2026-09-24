/**
 * `ChartPill`'s own behaviour, isolated from any node view, pure props in,
 * the same seam `MoreEditor`/`MapPalette` use, so plain render tests suffice.
 * echarts is mocked the same way `EChart.test.tsx` does it, since jsdom
 * cannot render a real chart.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { PlotKindInfo } from "@/lib/api/client"
import { ChartPill, type ChartPillActions } from "./ChartPill"

const setOption = vi.fn()
const getDataURL = vi.fn(() => "data:image/png;base64,x")
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn(), getDataURL }))
vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

afterEach(() => {
  vi.clearAllMocks()
})

const KIND: PlotKindInfo = {
  name: "capacity",
  title: "Capacity",
  needs_results: true,
  chart_types: ["bar", "horizontal_bar"],
  default_chart: "bar",
  params: [],
  frame_defaults: { title: "Capacity", subtitle: null, unit: "MW" },
}

function editActions(
  overrides: Partial<NonNullable<ChartPillActions["edit"]>> = {},
): NonNullable<ChartPillActions["edit"]> {
  return {
    kind: KIND,
    paramValues: {},
    onParamChange: vi.fn(),
    effectiveChart: null,
    onDelete: vi.fn(),
    ...overrides,
  }
}

function actions(overrides: Partial<ChartPillActions> = {}): ChartPillActions {
  return {
    chart: null,
    option: { series: [{ type: "bar", data: [1] }] },
    title: "Capacity",
    edit: editActions(),
    ...overrides,
  }
}

describe("ChartPill", () => {
  it("shows the width control only inside a row", () => {
    const { rerender } = render(
      <ChartPill inRow={false} widthValue="full" onWidth={vi.fn()} actions={actions()} />,
    )
    expect(screen.queryByRole("group", { name: "Chart width" })).not.toBeInTheDocument()

    rerender(<ChartPill inRow widthValue="1/2" onWidth={vi.fn()} actions={actions()} />)
    const group = screen.getByRole("group", { name: "Chart width" })
    expect(group).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "1/3" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "1/2" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "2/3" })).toBeInTheDocument()
  })

  it("marks the current width pressed and fires onWidth for another", async () => {
    const onWidth = vi.fn()
    render(<ChartPill inRow widthValue="1/2" onWidth={onWidth} actions={actions()} />)

    expect(screen.getByRole("button", { name: "1/2" })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("button", { name: "1/3" })).toHaveAttribute("aria-pressed", "false")

    await userEvent.click(screen.getByRole("button", { name: "2/3" }))
    expect(onWidth).toHaveBeenCalledWith("2/3")
  })

  it("renders every pill action for a plot node", () => {
    render(<ChartPill inRow={false} widthValue="full" onWidth={vi.fn()} actions={actions()} />)

    expect(screen.getByRole("button", { name: "Parameters" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument()
  })

  it("disables Parameters when the node's kind isn't a registered one", () => {
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ edit: editActions({ kind: undefined }) })}
      />,
    )
    expect(screen.getByRole("button", { name: "Parameters" })).toBeDisabled()
  })

  it("calls onDelete when Delete is clicked, no confirmation", async () => {
    const onDelete = vi.fn()
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ edit: editActions({ onDelete }) })}
      />,
    )

    await userEvent.click(screen.getByRole("button", { name: "Delete" }))
    expect(onDelete).toHaveBeenCalledTimes(1)
  })

  it("downloads a PNG from the live chart instance when one is mounted", async () => {
    const chart = { getDataURL, setOption, dispose: vi.fn(), resize: vi.fn() } as unknown as ChartPillActions["chart"]
    render(
      <ChartPill inRow={false} widthValue="full" onWidth={vi.fn()} actions={actions({ chart, title: "My chart" })} />,
    )

    await userEvent.click(screen.getByRole("button", { name: "Download PNG" }))
    expect(getDataURL).toHaveBeenCalled()
  })

  it("does nothing when PNG is clicked before the chart has mounted", async () => {
    render(<ChartPill inRow={false} widthValue="full" onWidth={vi.fn()} actions={actions({ chart: null })} />)

    await userEvent.click(screen.getByRole("button", { name: "Download PNG" }))
    expect(getDataURL).not.toHaveBeenCalled()
  })

  it("shows an active Regenerate in place of Parameters when the node names no kind", () => {
    const run = vi.fn()
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ edit: editActions({ kind: undefined, regenerate: { run, pending: false } }) })}
      />,
    )

    const regenerate = screen.getByRole("button", { name: "Regenerate" })
    expect(regenerate).not.toBeDisabled()
    expect(screen.queryByRole("button", { name: "Parameters" })).not.toBeInTheDocument()
  })

  it("calls regenerate.run when Regenerate is clicked", async () => {
    const run = vi.fn()
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ edit: editActions({ kind: undefined, regenerate: { run, pending: false } }) })}
      />,
    )

    await userEvent.click(screen.getByRole("button", { name: "Regenerate" }))
    expect(run).toHaveBeenCalledTimes(1)
  })

  it("disables Regenerate while pending, without calling run again", async () => {
    const run = vi.fn()
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ edit: editActions({ kind: undefined, regenerate: { run, pending: true } }) })}
      />,
    )

    const regenerate = screen.getByRole("button", { name: "Regenerate" })
    expect(regenerate).toBeDisabled()
    await userEvent.click(regenerate)
    expect(run).not.toHaveBeenCalled()
  })

  it("disables Regenerate, no spinner, when the action itself is marked disabled", async () => {
    const run = vi.fn()
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({
          edit: editActions({ kind: undefined, regenerate: { run, pending: false, disabled: true } }),
        })}
      />,
    )

    const regenerate = screen.getByRole("button", { name: "Regenerate" })
    expect(regenerate).toBeDisabled()
    await userEvent.click(regenerate)
    expect(run).not.toHaveBeenCalled()
  })

  it("opens a fullscreen dialog hosting a second chart off the same option", async () => {
    render(<ChartPill inRow={false} widthValue="full" onWidth={vi.fn()} actions={actions({ title: "My chart" })} />)
    expect(init).not.toHaveBeenCalled()

    await userEvent.click(screen.getByRole("button", { name: "Fullscreen" }))

    expect(await screen.findByRole("dialog")).toBeInTheDocument()
    expect(screen.getByText("My chart")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalledTimes(1))
  })

  it("renders no edit actions when edit is absent, view-only", () => {
    render(<ChartPill inRow={false} widthValue="full" onWidth={vi.fn()} actions={actions({ edit: undefined })} />)

    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Parameters" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Regenerate" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
  })

  it("renders extra actions between Fullscreen and Delete", () => {
    const { container } = render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ extra: <button type="button" aria-label="Extra">Extra</button> })}
      />,
    )

    const names = Array.from(container.querySelectorAll("button")).map((b) => b.getAttribute("aria-label"))
    expect(names).toEqual(["Parameters", "Download PNG", "Fullscreen", "Extra", "Delete"])
  })
})
