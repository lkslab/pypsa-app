/**
 * `plotDirective`'s React node view, mounted through a real Tiptap editor
 * (`EditorContent`) so `ReactNodeViewRenderer`'s portal is exercised the same
 * way `ReportEditor` uses it. This is also the probe that context (here,
 * `PlotDataProvider`) actually reaches a node view portaled outside the
 * `PlotDataProvider` component's own DOM subtree, if it didn't,
 * `usePlotRender` would throw the moment a node mounted, and every test
 * below would fail at render time. echarts itself is mocked the same way
 * `EChart.test.tsx` does it, since jsdom cannot render a real chart.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { EditorContent } from "@tiptap/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { NetworkResponse, PlotKindsResponse, PlotRenderResponse } from "@/lib/api/client"
import { useTabStore } from "@/stores/tabs"
import { stubFetch, testQueryClient, type FetchStub, type RecordedRequest } from "@/test/query-harness"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { PlotDataProvider } from "./plot-data"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

let http: FetchStub

const network = (id: string, name: string): NetworkResponse => ({
  id,
  filename: `${name}.nc`,
  name,
  created_at: "2026-01-01T00:00:00Z",
  project_id: "p1",
  effective_role: "editor",
  record_missing: false,
})

function renderResponse(kind: string, networkId: string, overrides: Partial<PlotRenderResponse> = {}): PlotRenderResponse {
  return {
    kind,
    network_id: networkId,
    chart: "bar",
    params: {},
    option: { title: { text: "dropped" }, series: [{ type: "bar", name: "Gas", data: [1] }] },
    frame: { columns: ["a"], rows: [[1]] },
    frame_defaults: { title: `${kind} default title`, subtitle: null, unit: "MW" },
    ...overrides,
  }
}

/** The discovery payload for every node view test that selects a node, the
 * one `bus_carrier` param backs the clear-deletes-the-key test below, and
 * the `energy` entry covers the tests that mount a second, differently-kinded
 * node without ever selecting it. */
const PLOT_KINDS: PlotKindsResponse = {
  kinds: [
    {
      name: "capacity",
      title: "Capacity",
      needs_results: true,
      chart_types: ["bar", "horizontal_bar"],
      default_chart: "bar",
      params: [
        { name: "bus_carrier", type: "string", default: null, required: false, role: "bus_carrier", choices: null },
      ],
      frame_defaults: { title: "capacity default title", subtitle: null, unit: "MW" },
    },
    {
      name: "energy",
      title: "Energy",
      needs_results: true,
      chart_types: ["area", "line"],
      default_chart: "area",
      params: [],
      frame_defaults: { title: "energy default title", subtitle: null, unit: "MWh" },
    },
  ],
}

function routeNetwork(id: string, name: string) {
  // The path is built from a variable, so it isn't a literal `apiPath` the
  // harness's overload can schema-check at compile time, the explicit
  // status opts out the same way a hand-typed error body would.
  http.route(`/api/v1/networks/${id}`, network(id, name), 200)
  http.route(
    `/api/v1/networks/${id}/components/Carrier`,
    { columns: [], component: "Carrier", data: [], dtypes: {}, index: [], limit: 500, offset: 0, total: 0 },
    200,
  )
}

function mount(markdown: string, editable = true) {
  const editor = newReportEditor({ content: markdown, editable })
  const qc = testQueryClient()
  const utils = render(
    <QueryClientProvider client={qc}>
      <PlotDataProvider>
        <EditorContent editor={editor} />
      </PlotDataProvider>
    </QueryClientProvider>,
  )
  return { editor, ...utils }
}

/** Position of the nth (0-indexed) `plotDirective` node in the document, for
 * driving a `NodeSelection` the way clicking the chart would. */
function plotPos(editor: ReturnType<typeof newReportEditor>, index = 0): number {
  let seen = 0
  let found: number | undefined
  editor.state.doc.descendants((node, pos) => {
    if (node.type.name === "plotDirective") {
      if (seen === index) found = pos
      seen += 1
    }
  })
  if (found === undefined) throw new Error("no plotDirective node found")
  return found
}

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/plots/kinds", PLOT_KINDS)
  http.route("/api/v1/projects/p1/contents", { networks: [], reports: [], runs: [], sessions: [] })
  useTabStore.setState({ activeProjectId: "p1" })
})

afterEach(() => {
  vi.clearAllMocks()
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

describe("PlotNodeView", () => {
  it("issues exactly one batch request with two specs for two plot nodes", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    routeNetwork("22222222-2222-2222-2222-222222222222", "Alt case")
    http.route("/api/v1/plots/batch", (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string; kind: string; network_id: string }[] }
      const results: Record<string, { ok: PlotRenderResponse }> = {}
      for (const spec of body.specs) results[spec.key] = { ok: renderResponse(spec.kind, spec.network_id) }
      return { results }
    })

    mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}\n\n::plot{kind="energy" network="22222222-2222-2222-2222-222222222222"}')

    await waitFor(() => expect(init).toHaveBeenCalledTimes(2))

    const batchRequests = http.requests.filter((r) => r.path === "/api/v1/plots/batch")
    expect(batchRequests).toHaveLength(1)
    expect((batchRequests[0].body as { specs: unknown[] }).specs).toHaveLength(2)
  })

  it("renders the option bound through bindPlotOption (title dropped, series coloured)", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}')

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [option] = setOption.mock.calls.at(-1) as [Record<string, unknown>]
    expect(option).not.toHaveProperty("title")
    const series = option.series as { itemStyle: { color: string } }[]
    expect(series[0].itemStyle.color).toEqual(expect.any(String))
  })

  it("does not re-bind the option on an unrelated edit elsewhere in the document", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { editor } = mount(
      'Overview.\n\n::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}',
    )
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const callsAfterInitialRender = setOption.mock.calls.length

    // Tiptap re-renders every position-tracked node view on each editor
    // update, not just the one that changed, typing in the leading
    // paragraph re-renders the plot node view too, on every keystroke.
    for (let i = 0; i < 5; i++) {
      editor.chain().focus(1).insertContent("x").run()
    }
    await waitFor(() => expect(editor.getText()).toContain("xxxxx"))

    expect(setOption).toHaveBeenCalledTimes(callsAfterInitialRender)
  })

  it("beats a kind default with a frame attr override", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    // A leading paragraph keeps ProseMirror's initial selection off the sole
    // atom node below, an atom-only document otherwise resolves its very
    // first selection onto the node itself, which would render this field as
    // an editable input (a `value`, not text `findByText` can match) instead
    // of the static text this test means to check.
    mount('Overview.\n\n::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111" title="My custom title"}')

    expect(await screen.findByText("My custom title")).toBeInTheDocument()
    expect(screen.queryByText("capacity default title")).not.toBeInTheDocument()
  })

  it("shows a ghost prompt for a blank field only while the node is selected", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { editor } = mount('Overview.\n\n::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    // Caption has no kind-level default, so unselected it renders nothing.
    expect(screen.queryByText(/Add a caption/)).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText("Add a caption…")).not.toBeInTheDocument()

    editor.commands.setNodeSelection(plotPos(editor))

    expect(await screen.findByPlaceholderText("Add a caption…")).toBeInTheDocument()
  })

  it("never offers an editing surface in a read-only document, even selected", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { editor } = mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}', false)
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(plotPos(editor))

    expect(screen.queryByPlaceholderText("Add a caption…")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("title")).not.toBeInTheDocument()
    // The pill only mounts for `selected && editable`, selected here, but
    // not editable, so no pill control (Delete is unique to it) shows either.
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
  })

  it("shows a batch item's error in the frame slot instead of a chart", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { error: { status: 422, detail: "unknown carrier" } } },
    })

    mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}')

    expect(await screen.findByText("unknown carrier")).toBeInTheDocument()
    expect(init).not.toHaveBeenCalled()
  })

  it("shows the same error on every node when the whole batch request fails", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    routeNetwork("22222222-2222-2222-2222-222222222222", "Alt case")
    http.route("/api/v1/plots/batch", { detail: "boom" }, 500)

    mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}\n\n::plot{kind="energy" network="22222222-2222-2222-2222-222222222222"}')

    // The two queries' error states can commit in separate React passes, so
    // `findAllByText` resolving on its first successful poll can catch the
    // DOM between them, wait for the assertion itself to hold, not just for
    // the text to exist once.
    await waitFor(() => expect(screen.getAllByText("boom")).toHaveLength(2))
    expect(init).not.toHaveBeenCalled()
  })

  it("excludes an invalid spec from the batch and shows it a Choose a network placeholder, without breaking its sibling", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string; kind: string; network_id: string }[] }
      const results: Record<string, { ok: PlotRenderResponse }> = {}
      for (const spec of body.specs) results[spec.key] = { ok: renderResponse(spec.kind, spec.network_id) }
      return { results }
    })

    // The second plot names no network at all.
    mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}\n\n::plot{kind="energy"}')

    expect(await screen.findByText("Choose a network")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalledTimes(1))

    const batchRequests = http.requests.filter((r) => r.path === "/api/v1/plots/batch")
    expect(batchRequests).toHaveLength(1)
    const specs = (batchRequests[0].body as { specs: { network_id: string }[] }).specs
    expect(specs).toHaveLength(1)
    expect(specs[0].network_id).toBe("11111111-1111-1111-1111-111111111111")
  })

  it("excludes a spec whose network isn't shaped like a network id, without breaking its sibling", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    // Routed too, even though it's invalid as a network id, the node view's
    // carrier-colour lookup still fires on whatever string sits in the
    // attr, and this pins that this test's failure mode is the directed
    // message, not an unrelated crash from an unstubbed fetch.
    routeNetwork("base-case", "Not really a network")
    http.route("/api/v1/plots/batch", (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string; kind: string; network_id: string }[] }
      const results: Record<string, { ok: PlotRenderResponse }> = {}
      for (const spec of body.specs) results[spec.key] = { ok: renderResponse(spec.kind, spec.network_id) }
      return { results }
    })

    // The second plot names a network by a human label, not an id, the
    // request body's `network_id` is a pydantic UUID field, so this would
    // 422 the whole batch (including the first, valid, spec) if it were let
    // through.
    mount(
      '::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}\n\n::plot{kind="energy" network="base-case"}',
    )

    expect(await screen.findByText("This plot's network is not a network id")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalledTimes(1))

    const batchRequests = http.requests.filter((r) => r.path === "/api/v1/plots/batch")
    expect(batchRequests).toHaveLength(1)
    const specs = (batchRequests[0].body as { specs: { network_id: string }[] }).specs
    expect(specs).toHaveLength(1)
    expect(specs[0].network_id).toBe("11111111-1111-1111-1111-111111111111")
  })

  it("shows a directed message for a plot naming no kind", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")

    mount('::plot{network="11111111-1111-1111-1111-111111111111"}')

    expect(await screen.findByText("This plot names no kind")).toBeInTheDocument()
    expect(http.requests.some((r) => r.path === "/api/v1/plots/batch")).toBe(false)
  })

  it("leads with the kind message when both kind and network are missing", async () => {
    mount("::plot{}")

    expect(await screen.findByText("This plot names no kind")).toBeInTheDocument()
    expect(screen.queryByText("This plot names no network")).not.toBeInTheDocument()
  })

  it("keeps the full height for a top-level width attr outside a row", () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { container } = mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111" width="1/2"}')

    const skeleton = container.querySelector(".animate-pulse") as HTMLElement
    expect(skeleton.style.height).toBe("420px")
  })

  it("honors a width attr on a plot inside a row", () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { container } = mount(':::row\n\n::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111" width="1/2"}\n\n:::')

    const skeleton = container.querySelector(".animate-pulse") as HTMLElement
    expect(skeleton.style.height).toBe("340px")
  })

  it("carries the width class as a data-width attr for the row's flex-basis CSS when inside a row", () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { container } = mount(
      ':::row\n\n::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111" width="1/3"}\n\n:::',
    )

    const node = container.querySelector('[data-type="plotDirective"]') as HTMLElement
    expect(node).toHaveAttribute("data-width", "1/3")
  })

  it("carries no data-width attr for a top-level node outside a row", () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { container } = mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111" width="1/3"}')

    const node = container.querySelector('[data-type="plotDirective"]') as HTMLElement
    expect(node).not.toHaveAttribute("data-width")
  })

  it("shows the pill only once a node is both selected and the document is editable", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { editor } = mount('Overview.\n\n::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}')
    await waitFor(() => expect(init).toHaveBeenCalled())
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()

    editor.commands.setNodeSelection(plotPos(editor))

    expect(await screen.findByRole("button", { name: "Delete" })).toBeInTheDocument()
  })

  it("clears fresh once the pill first shows it, so a later reselect doesn't reopen the popover", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    // Markdown never carries `fresh` (it's editor-only state), so the slash item's own
    // insert is mimicked directly through `insertContentAt` rather than parsed markdown.
    const { editor } = mount("Overview.")
    editor.commands.insertContentAt(editor.state.doc.content.size, {
      type: "plotDirective",
      attrs: { kind: "capacity", network: "11111111-1111-1111-1111-111111111111", fresh: true },
    })
    editor.commands.setNodeSelection(plotPos(editor))

    // `fresh: true` opens the params popover immediately, no click on "Parameters" needed.
    expect(await screen.findByLabelText("bus_carrier")).toBeInTheDocument()

    // Once shown, the node's own `fresh` attr is cleared back to `false`...
    await waitFor(() => {
      let attrs: Record<string, unknown> | undefined
      editor.state.doc.descendants((node) => {
        if (node.type.name === "plotDirective") attrs = node.attrs
      })
      expect(attrs?.fresh).toBe(false)
    })

    // ...so deselecting (moving the cursor into the leading paragraph) and reselecting the
    // chart later mounts a fresh pill without reopening the popover a second time.
    editor.commands.setTextSelection(1)
    await waitFor(() => expect(screen.queryByLabelText("bus_carrier")).not.toBeInTheDocument())

    editor.commands.setNodeSelection(plotPos(editor))
    expect(await screen.findByRole("button", { name: "Parameters" })).toBeInTheDocument()
    expect(screen.queryByLabelText("bus_carrier")).not.toBeInTheDocument()
  })

  it("keeps the fresh-clear out of history, so one undo after insert removes the node instead of just re-flipping fresh", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { editor } = mount("Overview.")
    editor.commands.insertContentAt(editor.state.doc.content.size, {
      type: "plotDirective",
      attrs: { kind: "capacity", network: "11111111-1111-1111-1111-111111111111", fresh: true },
    })
    editor.commands.setNodeSelection(plotPos(editor))

    // Wait for the fresh-clear effect to actually fire, the same signal the test above uses.
    await waitFor(() => {
      let attrs: Record<string, unknown> | undefined
      editor.state.doc.descendants((node) => {
        if (node.type.name === "plotDirective") attrs = node.attrs
      })
      expect(attrs?.fresh).toBe(false)
    })

    editor.commands.undo()

    let found = false
    editor.state.doc.descendants((node) => {
      if (node.type.name === "plotDirective") found = true
    })
    expect(found).toBe(false)
  })

  it("clearing a param deletes the key instead of persisting an empty override, and re-renders without it", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })
    http.route("/api/v1/plots/render", (request: RecordedRequest) => {
      const body = request.body as { kind: string; network_id: string }
      return renderResponse(body.kind, body.network_id)
    })

    const { editor } = mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(plotPos(editor))
    await userEvent.click(await screen.findByRole("button", { name: "Parameters" }))
    const busCarrier = await screen.findByLabelText("bus_carrier")

    fireEvent.change(busCarrier, { target: { value: "AC" } })
    fireEvent.blur(busCarrier)

    await waitFor(() => {
      let attrs: Record<string, unknown> | undefined
      editor.state.doc.descendants((node) => {
        if (node.type.name === "plotDirective") attrs = node.attrs
      })
      expect((attrs?.params as Record<string, string> | undefined)?.bus_carrier).toBe("AC")
    })
    await waitFor(() => {
      const body = http.requests.filter((r) => r.path === "/api/v1/plots/render").at(-1)?.body as {
        params: Record<string, string>
      }
      expect(body.params).toMatchObject({ bus_carrier: "AC" })
    })

    fireEvent.change(busCarrier, { target: { value: "" } })
    fireEvent.blur(busCarrier)

    await waitFor(() => {
      let attrs: Record<string, unknown> | undefined
      editor.state.doc.descendants((node) => {
        if (node.type.name === "plotDirective") attrs = node.attrs
      })
      expect(attrs?.params).not.toHaveProperty("bus_carrier")
    })
    await waitFor(() => {
      const body = http.requests.filter((r) => r.path === "/api/v1/plots/render").at(-1)?.body as {
        params: Record<string, string>
      }
      expect(body.params).not.toHaveProperty("bus_carrier")
    })
  })

  it("writes a typed ghost field into node attrs and round trips through editorMarkdown", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "11111111-1111-1111-1111-111111111111") } },
    })

    const { editor } = mount('Overview.\n\n::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(plotPos(editor))
    const caption = await screen.findByLabelText("caption")
    fireEvent.change(caption, { target: { value: "My caption" } })

    await waitFor(() => {
      let attrs: Record<string, unknown> | undefined
      editor.state.doc.descendants((node) => {
        if (node.type.name === "plotDirective") attrs = node.attrs
      })
      expect(attrs?.caption).toBe("My caption")
    })
    expect(editorMarkdown(editor)).toContain('caption="My caption"')
  })

  it("picking a kind writes the new kind and resets params to {} in one update", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    http.route("/api/v1/plots/batch", (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string; kind: string; network_id: string }[] }
      const results: Record<string, { ok: PlotRenderResponse }> = {}
      for (const spec of body.specs) results[spec.key] = { ok: renderResponse(spec.kind, spec.network_id) }
      return { results }
    })
    // Picking a kind resolves through the single-render path, not the batch
    // (the batch window already closed by the time it fires).
    http.route("/api/v1/plots/render", (request: RecordedRequest) => {
      const body = request.body as { kind: string; network_id: string }
      return renderResponse(body.kind, body.network_id)
    })

    const { editor } = mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111" bus_carrier="AC"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(plotPos(editor))
    await userEvent.click(await screen.findByRole("button", { name: "Parameters" }))

    await userEvent.click(screen.getByRole("combobox", { name: "Kind" }))
    await userEvent.click(await screen.findByRole("option", { name: "Energy" }))

    await waitFor(() => {
      let attrs: Record<string, unknown> | undefined
      editor.state.doc.descendants((node) => {
        if (node.type.name === "plotDirective") attrs = node.attrs
      })
      expect(attrs?.kind).toBe("energy")
      expect(attrs?.params).toEqual({})
    })
  })

  it("picking a network updates the network attr", async () => {
    routeNetwork("11111111-1111-1111-1111-111111111111", "Base case")
    routeNetwork("22222222-2222-2222-2222-222222222222", "Alt case")
    http.route("/api/v1/plots/batch", (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string; kind: string; network_id: string }[] }
      const results: Record<string, { ok: PlotRenderResponse }> = {}
      for (const spec of body.specs) results[spec.key] = { ok: renderResponse(spec.kind, spec.network_id) }
      return { results }
    })
    http.route("/api/v1/projects/p1/contents", {
      networks: [
        { id: "11111111-1111-1111-1111-111111111111", name: "Base case" },
        { id: "22222222-2222-2222-2222-222222222222", name: "Alt case" },
      ],
      reports: [],
      runs: [],
      sessions: [],
    })
    // Picking a network resolves through the single-render path, not the batch.
    http.route("/api/v1/plots/render", (request: RecordedRequest) => {
      const body = request.body as { kind: string; network_id: string }
      return renderResponse(body.kind, body.network_id)
    })

    const { editor } = mount('::plot{kind="capacity" network="11111111-1111-1111-1111-111111111111"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(plotPos(editor))
    await userEvent.click(await screen.findByRole("button", { name: "Parameters" }))

    await userEvent.click(screen.getByRole("combobox", { name: "Network" }))
    await userEvent.click(await screen.findByRole("option", { name: "Alt case" }))

    await waitFor(() => {
      let attrs: Record<string, unknown> | undefined
      editor.state.doc.descendants((node) => {
        if (node.type.name === "plotDirective") attrs = node.attrs
      })
      expect(attrs?.network).toBe("22222222-2222-2222-2222-222222222222")
    })
  })

  it("shows a Choose a network placeholder instead of a directed error message once a network is missing", async () => {
    mount('::plot{kind="capacity"}')

    expect(await screen.findByText("Choose a network")).toBeInTheDocument()
    expect(screen.queryByText("This plot names no network")).not.toBeInTheDocument()
    expect(http.requests.some((r) => r.path === "/api/v1/plots/batch")).toBe(false)
  })
})
