/**
 * `plotDirective`'s React node view, mounted through a real Tiptap editor
 * (`EditorContent`) so `ReactNodeViewRenderer`'s portal is exercised the same
 * way `ReportEditor` uses it — this is also the probe that context (here,
 * `PlotDataProvider`) actually reaches a node view portaled outside the
 * `PlotDataProvider` component's own DOM subtree: if it didn't,
 * `usePlotRender` would throw the moment a node mounted, and every test
 * below would fail at render time. echarts itself is mocked the same way
 * `EChart.test.tsx` does it, since jsdom cannot render a real chart.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { NetworkResponse, PlotRenderResponse } from "@/lib/api/client"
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

function routeNetwork(id: string, name: string) {
  // The path is built from a variable, so it isn't a literal `apiPath` the
  // harness's overload can schema-check at compile time — the explicit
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
})

afterEach(() => {
  vi.clearAllMocks()
})

describe("PlotNodeView", () => {
  it("issues exactly one batch request with two specs for two plot nodes", async () => {
    routeNetwork("n1", "Base case")
    routeNetwork("n2", "Alt case")
    http.route("/api/v1/plots/batch", (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string; kind: string; network_id: string }[] }
      const results: Record<string, { ok: PlotRenderResponse }> = {}
      for (const spec of body.specs) results[spec.key] = { ok: renderResponse(spec.kind, spec.network_id) }
      return { results }
    })

    mount('::plot{kind="capacity" network="n1"}\n\n::plot{kind="energy" network="n2"}')

    await waitFor(() => expect(init).toHaveBeenCalledTimes(2))

    const batchRequests = http.requests.filter((r) => r.path === "/api/v1/plots/batch")
    expect(batchRequests).toHaveLength(1)
    expect((batchRequests[0].body as { specs: unknown[] }).specs).toHaveLength(2)
  })

  it("renders the option bound through bindPlotOption (title dropped, series coloured)", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "n1") } },
    })

    mount('::plot{kind="capacity" network="n1"}')

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [option] = setOption.mock.calls.at(-1) as [Record<string, unknown>]
    expect(option).not.toHaveProperty("title")
    const series = option.series as { itemStyle: { color: string } }[]
    expect(series[0].itemStyle.color).toEqual(expect.any(String))
  })

  it("beats a kind default with a frame attr override", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "n1") } },
    })

    // A leading paragraph keeps ProseMirror's initial selection off the sole
    // atom node below — an atom-only document otherwise resolves its very
    // first selection onto the node itself, which would render this field as
    // an editable input (a `value`, not text `findByText` can match) instead
    // of the static text this test means to check.
    mount('Overview.\n\n::plot{kind="capacity" network="n1" title="My custom title"}')

    expect(await screen.findByText("My custom title")).toBeInTheDocument()
    expect(screen.queryByText("capacity default title")).not.toBeInTheDocument()
  })

  it("shows a ghost prompt for a blank field only while the node is selected", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "n1") } },
    })

    const { editor } = mount('Overview.\n\n::plot{kind="capacity" network="n1"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    // Caption has no kind-level default, so unselected it renders nothing.
    expect(screen.queryByText(/Add a caption/)).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText("Add a caption…")).not.toBeInTheDocument()

    editor.commands.setNodeSelection(plotPos(editor))

    expect(await screen.findByPlaceholderText("Add a caption…")).toBeInTheDocument()
  })

  it("never offers an editing surface in a read-only document, even selected", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "n1") } },
    })

    const { editor } = mount('::plot{kind="capacity" network="n1"}', false)
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(plotPos(editor))

    expect(screen.queryByPlaceholderText("Add a caption…")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("title")).not.toBeInTheDocument()
  })

  it("shows a batch item's error in the frame slot instead of a chart", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { error: { status: 422, detail: "unknown carrier" } } },
    })

    mount('::plot{kind="capacity" network="n1"}')

    expect(await screen.findByText("unknown carrier")).toBeInTheDocument()
    expect(init).not.toHaveBeenCalled()
  })

  it("shows the same error on every node when the whole batch request fails", async () => {
    routeNetwork("n1", "Base case")
    routeNetwork("n2", "Alt case")
    http.route("/api/v1/plots/batch", { detail: "boom" }, 500)

    mount('::plot{kind="capacity" network="n1"}\n\n::plot{kind="energy" network="n2"}')

    // The two queries' error states can commit in separate React passes, so
    // `findAllByText` resolving on its first successful poll can catch the
    // DOM between them — wait for the assertion itself to hold, not just for
    // the text to exist once.
    await waitFor(() => expect(screen.getAllByText("boom")).toHaveLength(2))
    expect(init).not.toHaveBeenCalled()
  })

  it("excludes an invalid spec from the batch and shows it a directed message, without breaking its sibling", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string; kind: string; network_id: string }[] }
      const results: Record<string, { ok: PlotRenderResponse }> = {}
      for (const spec of body.specs) results[spec.key] = { ok: renderResponse(spec.kind, spec.network_id) }
      return { results }
    })

    // The second plot names no network at all.
    mount('::plot{kind="capacity" network="n1"}\n\n::plot{kind="energy"}')

    expect(await screen.findByText("This plot names no network")).toBeInTheDocument()
    await waitFor(() => expect(init).toHaveBeenCalledTimes(1))

    const batchRequests = http.requests.filter((r) => r.path === "/api/v1/plots/batch")
    expect(batchRequests).toHaveLength(1)
    const specs = (batchRequests[0].body as { specs: { network_id: string }[] }).specs
    expect(specs).toHaveLength(1)
    expect(specs[0].network_id).toBe("n1")
  })

  it("shows a directed message for a plot naming no kind", async () => {
    routeNetwork("n1", "Base case")

    mount('::plot{network="n1"}')

    expect(await screen.findByText("This plot names no kind")).toBeInTheDocument()
    expect(http.requests.some((r) => r.path === "/api/v1/plots/batch")).toBe(false)
  })

  it("keeps the full height for a top-level width attr outside a row", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "n1") } },
    })

    const { container } = mount('::plot{kind="capacity" network="n1" width="1/2"}')

    const skeleton = container.querySelector(".animate-pulse") as HTMLElement
    expect(skeleton.style.height).toBe("420px")
  })

  it("honors a width attr on a plot inside a row", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "n1") } },
    })

    const { container } = mount(':::row\n\n::plot{kind="capacity" network="n1" width="1/2"}\n\n:::')

    const skeleton = container.querySelector(".animate-pulse") as HTMLElement
    expect(skeleton.style.height).toBe("340px")
  })

  it("writes a typed ghost field into node attrs and round trips through editorMarkdown", async () => {
    routeNetwork("n1", "Base case")
    http.route("/api/v1/plots/batch", {
      results: { "0": { ok: renderResponse("capacity", "n1") } },
    })

    const { editor } = mount('Overview.\n\n::plot{kind="capacity" network="n1"}')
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
})
