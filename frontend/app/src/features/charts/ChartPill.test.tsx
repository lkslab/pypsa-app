/**
 * `ChartPill`'s own behaviour, isolated from any node view, pure props in,
 * the same seam `MoreEditor`/`MapPalette` use, so plain render tests suffice.
 * echarts is mocked the same way `EChart.test.tsx` does it, since jsdom
 * cannot render a real chart.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { fixture } from "./compilers/test-fixtures"
import { ChartPill, type ChartPillActions } from "./ChartPill"

const setOption = vi.fn()
const getDataURL = vi.fn(() => "data:image/png;base64,x")
const init = vi.fn(() => ({
  setOption,
  dispose: vi.fn(),
  resize: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getDom: vi.fn(),
  getDataURL,
}))
vi.mock("echarts", () => ({ init }))
vi.mock("./map/MapDialog", () => ({
  default: ({ open, title }: { open: boolean; title: string }) =>
    open ? <div role="dialog" aria-label={title} /> : null,
}))

afterEach(() => {
  vi.clearAllMocks()
})

function editActions(
  overrides: Partial<NonNullable<ChartPillActions["edit"]>> = {},
): NonNullable<ChartPillActions["edit"]> {
  return {
    onDelete: vi.fn(),
    ...overrides,
  }
}

function actions(overrides: Partial<ChartPillActions> = {}): ChartPillActions {
  return {
    chart: null,
    payload: fixture("statistics.bar"),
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

  it("renders every pill action for a chart node", () => {
    render(<ChartPill inRow={false} widthValue="full" onWidth={vi.fn()} actions={actions()} />)

    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Download CSV" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument()
  })

  it("offers no CSV for a sankey payload, nor before the payload arrives", () => {
    const { rerender } = render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ payload: fixture("sankey.sankey") })}
      />,
    )
    expect(screen.queryByRole("button", { name: "Download CSV" })).not.toBeInTheDocument()

    rerender(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ payload: null })}
      />,
    )
    expect(screen.queryByRole("button", { name: "Download CSV" })).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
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
    const chart = {
      getDataURL,
      setOption,
      dispose: vi.fn(),
      resize: vi.fn(),
    } as unknown as ChartPillActions["chart"]
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ chart, title: "My chart" })}
      />,
    )

    await userEvent.click(screen.getByRole("button", { name: "Download PNG" }))
    expect(getDataURL).toHaveBeenCalled()
  })

  it("does nothing when PNG is clicked before the chart has mounted", async () => {
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ chart: null })}
      />,
    )

    await userEvent.click(screen.getByRole("button", { name: "Download PNG" }))
    expect(getDataURL).not.toHaveBeenCalled()
  })

  it("opens a fullscreen dialog that compiles the payload into its own EChart", async () => {
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ title: "My chart" })}
      />,
    )
    expect(init).not.toHaveBeenCalled()

    await userEvent.click(screen.getByRole("button", { name: "Fullscreen" }))

    expect(await screen.findByRole("dialog")).toBeInTheDocument()
    expect(screen.getByText("My chart")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls.at(-1) as [{ series: { type: string }[] }]
    expect(applied.series[0].type).toBe("bar")
  })

  it("renders no edit actions when edit is absent, view-only", () => {
    render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({ edit: undefined })}
      />,
    )

    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
  })

  it("renders extra actions between Fullscreen and Delete", () => {
    const { container } = render(
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={actions({
          extra: (
            <button type="button" aria-label="Extra">
              Extra
            </button>
          ),
        })}
      />,
    )

    const names = Array.from(container.querySelectorAll("button")).map((b) =>
      b.getAttribute("aria-label"),
    )
    expect(names).toEqual(["Download PNG", "Download CSV", "Fullscreen", "Extra", "Delete"])
  })

  describe("Open on map", () => {
    const pill = (a: ChartPillActions) =>
      render(<ChartPill inRow={false} widthValue="full" onWidth={vi.fn()} actions={a} />)

    it.each(["grid.cells", "geometry.choropleth"])("is present for %s", (name) => {
      pill(actions({ payload: fixture(name) }))
      expect(screen.getByRole("button", { name: "Open on map" })).toBeInTheDocument()
    })

    it("is absent for other payloads and for none", () => {
      const { unmount } = pill(actions({ payload: fixture("statistics.bar") }))
      expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
      unmount()
      pill(actions({ payload: null }))
      expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
    })

    it("is present in a read-only mount and opens a dialog titled with the chart", async () => {
      pill(actions({ payload: fixture("grid.cells"), edit: undefined }))
      await userEvent.click(screen.getByRole("button", { name: "Open on map" }))
      expect(await screen.findByRole("dialog", { name: "Capacity" })).toBeInTheDocument()
    })

    describe("map toggle slot", () => {
      const toggle = <button type="button">Add to map</button>
      it.each(["grid.cells", "geometry.choropleth"])("renders mapToggle for %s", (name) => {
        pill(actions({ payload: fixture(name), mapToggle: toggle }))
        expect(screen.getByRole("button", { name: "Add to map" })).toBeInTheDocument()
      })

      it("renders no mapToggle for a statistics payload or none", () => {
        const { unmount } = pill(actions({ payload: fixture("statistics.bar"), mapToggle: toggle }))
        expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
        unmount()
        pill(actions({ payload: null, mapToggle: toggle }))
        expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
      })
    })
  })
})
