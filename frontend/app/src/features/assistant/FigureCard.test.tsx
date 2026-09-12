/**
 * The FigureCard chart. Fetches its spec by id, binds it through EChart, and
 * offers fullscreen/PNG/Source actions. echarts itself is mocked the same way
 * EChart.test.tsx does it, since jsdom cannot render a real chart.
 *
 * The probe tests gate `dispatchAction` on `setOptionCalls` rather than just
 * throwing unconditionally, since real ECharts silently no-ops `dispatchAction`
 * until `setOption` has applied at least once, so a probe wired to fire
 * before that (the bug this guards against) would see every figure as
 * healthy. Throwing unconditionally would pass either way and prove nothing.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { FigurePart } from "@/lib/api/client"
import { keys } from "@/lib/api/queries"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { resetReportedFailuresForTest } from "./figure-render-failures"
import { FigureCard } from "./FigureCard"

const dispose = vi.fn()
const resize = vi.fn()
const getDataURL = vi.fn(() => "data:image/png;base64,xxx")
const dispatchAction = vi.fn()
let setOptionCalls = 0
const setOption = vi.fn(() => {
  setOptionCalls += 1
})
const init = vi.fn(() => ({ setOption, dispose, resize, dispatchAction, getDataURL }))

vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

afterEach(() => {
  vi.clearAllMocks()
  setOptionCalls = 0
  resetReportedFailuresForTest()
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

/** Same shape, a different series name, enough to give bindFigure a new
 * option identity so a `qc.setQueryData` stands in for a stream replace. */
function replacementSpec(seriesName: string) {
  return {
    ...SPEC,
    option: { ...SPEC.option, series: [{ ...SPEC.option.series[0], name: seriesName }] },
  }
}

const BAD_SPEC = {
  version: 1,
  option: { dataset: [{ id: "missing" }], series: [] },
  datasets: {},
}

function part(overrides: Partial<FigurePart> = {}): FigurePart {
  return {
    type: "figure",
    figure_id: "fig1",
    name: "Load duration curve",
    caption: "2023 vs 2024",
    media_type: "application/json",
    ...overrides,
  }
}

function renderCard(p: FigurePart) {
  return render(<FigureCard sessionId="s1" part={p} />, { wrapper: wrapper(testQueryClient()) })
}

function renderFailureRequests(fetch: ReturnType<typeof stubFetch>) {
  return fetch.requests.filter((r) => r.path.endsWith("render-failure"))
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
    expect(renderFailureRequests(fetch)).toHaveLength(0)
  })

  it("probes only after the option has actually applied, not from onInit", async () => {
    // Mirrors real ECharts, where dispatchAction no-ops before any setOption call.
    // A probe still wired to onInit would run first, see setOptionCalls at 0,
    // and never throw. This is the test that catches that regression.
    dispatchAction.mockImplementation(() => {
      if (setOptionCalls < 1) return
      throw new Error("showTip crashed")
    })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-broken", SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-broken/render-failure", {}, 204)

    renderCard(part({ figure_id: "fig-broken" }))

    expect(await screen.findByText("Tooltip broken")).toBeInTheDocument()
    await waitFor(() => expect(renderFailureRequests(fetch)).toHaveLength(1))
    expect(renderFailureRequests(fetch)[0]?.body).toEqual({ error: "showTip crashed" })
  })

  it("truncates a probe failure over the render-failure length cap before reporting it", async () => {
    const longMessage = "x".repeat(2500)
    dispatchAction.mockImplementation(() => {
      if (setOptionCalls < 1) return
      throw new Error(longMessage)
    })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-long", SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-long/render-failure", {}, 204)

    renderCard(part({ figure_id: "fig-long" }))

    expect(await screen.findByText("Tooltip broken")).toBeInTheDocument()
    await waitFor(() => expect(renderFailureRequests(fetch)).toHaveLength(1))
    const body = renderFailureRequests(fetch)[0]?.body as { error: string }
    expect(body.error).toHaveLength(2000)
    expect(body.error).toBe(longMessage.slice(0, 2000))
  })

  it("does not double-report the same figure id and error on a remount", async () => {
    dispatchAction.mockImplementation(() => {
      if (setOptionCalls < 1) return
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

    await waitFor(() => expect(renderFailureRequests(fetch)).toHaveLength(1))
  })

  it("re-probes a replaced figure and reports a tooltip failure the initial spec didn't have", async () => {
    // Healthy for the first setOption (the initial spec), broken from the second on
    // (the replacement), proving the replace path re-probes instead of trusting the
    // first result forever.
    dispatchAction.mockImplementation(() => {
      if (setOptionCalls < 2) return
      throw new Error("second boom")
    })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-replace", SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-replace/render-failure", {}, 204)
    const qc = testQueryClient()

    render(<FigureCard sessionId="s1" part={part({ figure_id: "fig-replace" })} />, {
      wrapper: wrapper(qc),
    })
    await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))
    expect(screen.queryByText("Tooltip broken")).not.toBeInTheDocument()

    qc.setQueryData(keys.agentFigure("s1", "fig-replace"), replacementSpec("2024"))

    expect(await screen.findByText("Tooltip broken")).toBeInTheDocument()
    await waitFor(() => expect(renderFailureRequests(fetch)).toHaveLength(1))
    expect(renderFailureRequests(fetch)[0]?.body).toEqual({ error: "second boom" })
  })

  it("clears the broken badge when a replacement fixes a previously broken tooltip", async () => {
    // Inverse of the above, broken for the first setOption, healthy from the second on.
    dispatchAction.mockImplementation(() => {
      if (setOptionCalls < 2) throw new Error("first boom")
    })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-fixed", SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-fixed/render-failure", {}, 204)
    const qc = testQueryClient()

    render(<FigureCard sessionId="s1" part={part({ figure_id: "fig-fixed" })} />, { wrapper: wrapper(qc) })
    expect(await screen.findByText("Tooltip broken")).toBeInTheDocument()

    qc.setQueryData(keys.agentFigure("s1", "fig-fixed"), replacementSpec("2024"))

    await waitFor(() => expect(screen.queryByText("Tooltip broken")).not.toBeInTheDocument())
  })

  it("reports a changed error on a replace even though the figure id already reported once", async () => {
    dispatchAction.mockImplementation(() => {
      throw new Error(setOptionCalls < 2 ? "boom A" : "boom B")
    })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-changed", SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-changed/render-failure", {}, 204)
    const qc = testQueryClient()

    render(<FigureCard sessionId="s1" part={part({ figure_id: "fig-changed" })} />, {
      wrapper: wrapper(qc),
    })
    await screen.findByText("Tooltip broken")

    qc.setQueryData(keys.agentFigure("s1", "fig-changed"), replacementSpec("2024"))

    await waitFor(() => expect(renderFailureRequests(fetch)).toHaveLength(2))
    expect(renderFailureRequests(fetch).map((r) => r.body)).toEqual([
      { error: "boom A" },
      { error: "boom B" },
    ])
  })

  it("renders the could-not-load slot when bindFigure throws on a bad dataset reference", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-bad", BAD_SPEC)

    renderCard(part({ figure_id: "fig-bad" }))

    expect(await screen.findByText("Could not load this figure.")).toBeInTheDocument()
    expect(init).not.toHaveBeenCalled()
  })

  it("posts a bindFigure throw through the render-failure mutation, deduped like a tooltip failure", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-bind-bad", BAD_SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-bind-bad/render-failure", {}, 204)

    renderCard(part({ figure_id: "fig-bind-bad" }))

    expect(await screen.findByText("Could not load this figure.")).toBeInTheDocument()
    await waitFor(() => expect(renderFailureRequests(fetch)).toHaveLength(1))
    expect(renderFailureRequests(fetch)[0]?.body).toEqual({
      error: 'figure references unknown dataset "missing"',
    })
  })

  it("does not double-report the same bindFigure failure on a remount", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-bind-remount", BAD_SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-bind-remount/render-failure", {}, 204)

    const { unmount } = renderCard(part({ figure_id: "fig-bind-remount" }))
    await screen.findByText("Could not load this figure.")
    unmount()

    renderCard(part({ figure_id: "fig-bind-remount" }))
    await screen.findByText("Could not load this figure.")

    await waitFor(() => expect(renderFailureRequests(fetch)).toHaveLength(1))
  })

  it("hides the tooltip-broken badge once a replacement makes bindFigure throw instead", async () => {
    // The badge is guarded by !failedToLoad rather than cleared through state,
    // since a bindFigure throw unmounts the chart (no more onOptionSet calls
    // to clear a stale "broken" state) -- the could-not-load slot must win
    // outright rather than rendering alongside a stale badge.
    dispatchAction.mockImplementation(() => {
      throw new Error("boom")
    })
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-broken-then-bad", SPEC)
    fetch.route("/api/v1/agent/sessions/s1/figures/fig-broken-then-bad/render-failure", {}, 204)
    const qc = testQueryClient()

    render(<FigureCard sessionId="s1" part={part({ figure_id: "fig-broken-then-bad" })} />, {
      wrapper: wrapper(qc),
    })
    expect(await screen.findByText("Tooltip broken")).toBeInTheDocument()

    qc.setQueryData(keys.agentFigure("s1", "fig-broken-then-bad"), BAD_SPEC)

    expect(await screen.findByText("Could not load this figure.")).toBeInTheDocument()
    expect(screen.queryByText("Tooltip broken")).not.toBeInTheDocument()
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
