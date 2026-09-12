/**
 * The FigureCard chart: fetches its spec by id, binds it through EChart, and
 * offers fullscreen/PNG/Source actions. echarts itself is mocked the same way
 * EChart.test.tsx does it, since jsdom cannot render a real chart; the probe
 * tests drive that mock's `dispatchAction` to simulate a broken tooltip.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { FigurePart } from "@/lib/api/client"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { FigureCard } from "./FigureCard"

const setOption = vi.fn()
const dispose = vi.fn()
const resize = vi.fn()
const dispatchAction = vi.fn()
const getDataURL = vi.fn(() => "data:image/png;base64,xxx")
const init = vi.fn(() => ({ setOption, dispose, resize, dispatchAction, getDataURL }))

vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

afterEach(() => {
  vi.clearAllMocks()
})

const SPEC = {
  version: 1,
  option: {
    dataset: [{ id: "ldc" }],
    xAxis: { type: "value" },
    yAxis: { type: "value" },
    series: [{ type: "line", name: "2023", datasetId: "ldc", encode: { x: "hour", y: "load" } }],
  },
  datasets: { ldc: { columns: ["hour", "load"], rows: [[1, 98.2], [2, 97.9]] } },
}

function part(overrides: Partial<FigurePart> = {}): FigurePart {
  return {
    type: "figure",
    figure_id: "fig1",
    interactive_id: "",
    name: "Load duration curve",
    caption: "2023 vs 2024",
    media_type: "application/json",
    ...overrides,
  }
}

function renderCard(p: FigurePart) {
  return render(<FigureCard sessionId="s1" part={p} />, { wrapper: wrapper(testQueryClient()) })
}

describe("FigureCard", () => {
  it("renders the header, caption and fetches the figure spec by id", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig1", SPEC)

    renderCard(part())

    expect(screen.getByText("Load duration curve")).toBeInTheDocument()
    expect(screen.getByText("2023 vs 2024")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalled())
    expect(fetch.requests.some((r) => r.path === "/api/v1/agent/sessions/s1/figures/fig1")).toBe(true)
  })

  it("probes the tooltip once rendered and shows nothing when it succeeds", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-ok", SPEC)

    renderCard(part({ figure_id: "fig-ok" }))

    await waitFor(() => expect(dispatchAction).toHaveBeenCalled())
    expect(screen.queryByText("Tooltip broken")).not.toBeInTheDocument()
    expect(fetch.requests.some((r) => r.path.endsWith("render-failure"))).toBe(false)
  })

  it("shows a broken-tooltip badge and reports the failure once when the probe throws", async () => {
    dispatchAction.mockImplementationOnce(() => {
      throw new Error("showTip crashed")
    })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-broken", SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-broken/render-failure", {}, 204)

    renderCard(part({ figure_id: "fig-broken" }))

    expect(await screen.findByText("Tooltip broken")).toBeInTheDocument()
    await waitFor(() =>
      expect(fetch.requests.filter((r) => r.path.endsWith("render-failure"))).toHaveLength(1),
    )
    const report = fetch.requests.find((r) => r.path.endsWith("render-failure"))
    expect(report?.body).toEqual({ error: "showTip crashed" })
  })

  it("does not double-report a probe failure for the same figure id on a remount", async () => {
    dispatchAction.mockImplementation(() => {
      throw new Error("showTip crashed")
    })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-remount", SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-remount/render-failure", {}, 204)

    const { unmount } = renderCard(part({ figure_id: "fig-remount" }))
    await screen.findByText("Tooltip broken")
    unmount()

    renderCard(part({ figure_id: "fig-remount" }))
    await screen.findByText("Tooltip broken")

    await waitFor(() =>
      expect(fetch.requests.filter((r) => r.path.endsWith("render-failure"))).toHaveLength(1),
    )
  })

  it("opens a fullscreen dialog with a second chart at viewport height", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-full", SPEC)
    const user = userEvent.setup()

    renderCard(part({ figure_id: "fig-full" }))
    await waitFor(() => expect(init).toHaveBeenCalledTimes(1))

    await user.click(screen.getByRole("button", { name: "Fullscreen" }))

    expect(await screen.findByRole("dialog")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalledTimes(2))
  })

  it("shows the pretty-printed option in the Source dialog", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-src", SPEC)
    const user = userEvent.setup()

    renderCard(part({ figure_id: "fig-src" }))
    await waitFor(() => expect(init).toHaveBeenCalled())

    await user.click(screen.getByRole("button", { name: "Source" }))

    const pre = await screen.findByText(/"dataset"/)
    expect(pre.textContent).toContain(JSON.stringify(SPEC.option, null, 2))
  })

  it("downloads a PNG from the live chart instance", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-png", SPEC)
    const user = userEvent.setup()
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})

    renderCard(part({ figure_id: "fig-png" }))
    await waitFor(() => expect(init).toHaveBeenCalled())

    await user.click(screen.getByRole("button", { name: "Download PNG" }))

    expect(getDataURL).toHaveBeenCalled()
    expect(clickSpy).toHaveBeenCalled()
    clickSpy.mockRestore()
  })
})
