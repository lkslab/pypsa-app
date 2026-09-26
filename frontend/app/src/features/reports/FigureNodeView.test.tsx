/**
 * `figureDirective`'s React node view, mounted through a real Tiptap editor
 * (`EditorContent`) the same way `PlotNodeView.test.tsx` does. This also
 * probes that `ReportProjectContext` reaches a node view portaled outside the
 * provider's own DOM subtree the way `PlotDataProvider`'s context does for a
 * plot node. echarts is mocked the same way
 * `EChart.test.tsx` does it, since jsdom cannot render a real chart.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { EditorContent } from "@tiptap/react"
import { QueryClientProvider, type QueryClient } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { FigureSpec } from "@/components/chart"
import { queryClient } from "@/lib/api/query-client"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { ReportProjectContext } from "./report-context"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

let http: FetchStub

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"

const SPEC: FigureSpec = {
  version: 1,
  option: {
    xAxis: { type: "category", data: ["a", "b"] },
    yAxis: { type: "value" },
    series: [{ type: "bar", name: "Gas", data: [1, 2] }],
  },
  datasets: {},
}

/** References a dataset that isn't in `datasets`, `bindFigure` throws on
 * this shape, the same failure mode `FigureChart.test.tsx`'s `BAD_SPEC`
 * exercises. */
const BAD_SPEC: FigureSpec = {
  version: 1,
  option: { dataset: [{ id: "missing" }], series: [] },
  datasets: {},
}

function figureRoute(figureId: string) {
  return `/api/v1/projects/${PROJECT_ID}/figures/${figureId}/figure.json`
}

function regenerateRoute(figureId: string) {
  return `/api/v1/projects/${PROJECT_ID}/figures/${figureId}/regenerate`
}

function metaRoute(figureId: string) {
  return `/api/v1/projects/${PROJECT_ID}/figures/${figureId}/meta.json`
}

function mount(markdown: string, editable = true, client?: QueryClient) {
  const editor = newReportEditor({ content: markdown, editable })
  const qc = client ?? testQueryClient()
  const utils = render(
    <QueryClientProvider client={qc}>
      <ReportProjectContext.Provider value={PROJECT_ID}>
        <EditorContent editor={editor} />
      </ReportProjectContext.Provider>
    </QueryClientProvider>,
  )
  return { editor, ...utils }
}

/** No `ReportProjectContext` provider at all, the defensive case a node
 * view portaled somewhere that never got one (or a report whose own fetch
 * hasn't resolved a project id yet) has to handle without getting stuck. */
function mountWithoutProject(markdown: string) {
  const editor = newReportEditor({ content: markdown, editable: true })
  const qc = testQueryClient()
  const utils = render(
    <QueryClientProvider client={qc}>
      <EditorContent editor={editor} />
    </QueryClientProvider>,
  )
  return { editor, ...utils }
}

/** Position of the nth (0-indexed) `figureDirective` node in the document,
 * for driving a `NodeSelection` the way clicking the figure would. */
function figurePos(editor: ReturnType<typeof newReportEditor>, index = 0): number {
  let seen = 0
  let found: number | undefined
  editor.state.doc.descendants((node, pos) => {
    if (node.type.name === "figureDirective") {
      if (seen === index) found = pos
      seen += 1
    }
  })
  if (found === undefined) throw new Error("no figureDirective node found")
  return found
}

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  vi.clearAllMocks()
})

describe("FigureNodeView", () => {
  it("renders an EChart inside the frame for a valid bundle", async () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    mount('::figure{id="fig1"}')

    await waitFor(() => expect(init).toHaveBeenCalledTimes(1))
    expect(setOption).toHaveBeenCalled()
  })

  it("shows an unavailable placeholder in the frame on a 404", async () => {
    http.route(figureRoute("missing"), { detail: "not found" }, 404)

    mount('::figure{id="missing"}')

    expect(await screen.findByText("This figure is unavailable.")).toBeInTheDocument()
    expect(init).not.toHaveBeenCalled()
  })

  it("shows the generic load-failed slot on a non-404 error, sibling content intact", async () => {
    http.route(figureRoute("fig1"), { detail: "boom" }, 500)

    // A leading paragraph keeps the sole atom node below from auto-selecting,
    // selected would render the title as an editable input instead of the
    // static text this test means to check.
    mount('Overview.\n\n::figure{id="fig1" title="My custom title"}')

    // The figure query retries a non-404 once, with a second of backoff
    // first, same rule `useProjectDiff` uses.
    expect(await screen.findByText("Could not load this figure.", {}, { timeout: 3000 })).toBeInTheDocument()
    // The frame's own text is directive-attr-only and independent of the
    // fetch, a failed load doesn't take it down too.
    expect(screen.getByText("My custom title")).toBeInTheDocument()
    expect(init).not.toHaveBeenCalled()
  })

  it("shows the load-failed slot instead of white-screening when bindFigure rejects the fetched spec", async () => {
    http.route(figureRoute("fig1"), BAD_SPEC, 200)

    mount('Overview.\n\n::figure{id="fig1" title="My custom title"}')

    expect(await screen.findByText("Could not load this figure.")).toBeInTheDocument()
    expect(screen.getByText("My custom title")).toBeInTheDocument()
    expect(init).not.toHaveBeenCalled()
  })

  it("shows a directed message for a figure naming no id", () => {
    mount("::figure{}")

    expect(screen.getByText("This figure names no id")).toBeInTheDocument()
    expect(http.requests).toHaveLength(0)
  })

  it("shows a directed message instead of a permanent loading shimmer when no project context is provided", () => {
    const { container } = mountWithoutProject('::figure{id="fig1"}')

    expect(screen.getByText("This figure has no project")).toBeInTheDocument()
    expect(container.querySelector(".animate-pulse")).not.toBeInTheDocument()
    expect(http.requests).toHaveLength(0)
  })

  it("shows a disabled Regenerate, not the plot node's Parameters wording, for a figure naming no id", () => {
    const { editor } = mount("::figure{}")

    editor.commands.setNodeSelection(figurePos(editor))

    const regenerate = screen.getByRole("button", { name: "Regenerate" })
    expect(regenerate).toBeDisabled()
    expect(screen.queryByRole("button", { name: "Parameters" })).not.toBeInTheDocument()
  })

  it("shows an active Regenerate in place of Parameters", async () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { editor } = mount('Overview.\n\n::figure{id="fig1"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(figurePos(editor))
    const regenerate = await screen.findByRole("button", { name: "Regenerate" })
    expect(regenerate).not.toBeDisabled()
    expect(screen.queryByRole("button", { name: "Parameters" })).not.toBeInTheDocument()
  })

  it("Regenerate queues the task, keeps the pill pending, then refetches figure.json once it settles", async () => {
    // A real poll cycle: `runTask`'s first sleep is 1s of real wall-clock time
    // before its first status poll, well past vitest's 5s default. And
    // `regenerateProjectFigure` invalidates through the app's own singleton
    // query client (`lib/api/query-client.ts`), not a hook-scoped one, so this
    // test mounts against that same client rather than an isolated
    // `testQueryClient()`, the only way to see the refetch it triggers.
    queryClient.clear()
    http.route(figureRoute("fig1"), SPEC, 200)
    http.route(
      regenerateRoute("fig1"),
      { message: "Task queued. Poll status_url for results.", status_url: "/api/v1/tasks/status/t1", task_id: "t1" },
      202,
    )
    http.route("/api/v1/tasks/status/t1", { task_id: "t1", state: "SUCCESS", result: {} }, 200)

    const { editor } = mount('Overview.\n\n::figure{id="fig1"}', true, queryClient)
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(figurePos(editor))
    const regenerate = await screen.findByRole("button", { name: "Regenerate" })

    await userEvent.click(regenerate)
    await waitFor(() => expect(regenerate).toBeDisabled())

    await waitFor(
      () => expect(http.requests.some((r) => r.method === "POST" && r.path === regenerateRoute("fig1"))).toBe(true),
      { timeout: 3000 },
    )
    await waitFor(
      () => {
        const figureGets = http.requests.filter((r) => r.method === "GET" && r.path === figureRoute("fig1"))
        expect(figureGets.length).toBeGreaterThanOrEqual(2)
      },
      { timeout: 5000 },
    )
    await waitFor(() => expect(regenerate).not.toBeDisabled())
    queryClient.clear()
  }, 10_000)

  it("keeps the full height for a top-level width attr outside a row", () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { container } = mount('::figure{id="fig1" width="1/2"}')

    const skeleton = container.querySelector(".animate-pulse") as HTMLElement
    expect(skeleton.style.height).toBe("420px")
  })

  it("honors a width attr on a figure inside a row", () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { container } = mount(':::row\n\n::figure{id="fig1" width="1/2"}\n\n:::')

    const skeleton = container.querySelector(".animate-pulse") as HTMLElement
    expect(skeleton.style.height).toBe("340px")
  })

  it("carries the width class as a data-width attr for the row's flex-basis CSS when inside a row", () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { container } = mount(':::row\n\n::figure{id="fig1" width="1/3"}\n\n:::')

    const node = container.querySelector('[data-type="figureDirective"]') as HTMLElement
    expect(node).toHaveAttribute("data-width", "1/3")
  })

  it("carries no data-width attr for a top-level node outside a row", () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { container } = mount('::figure{id="fig1" width="1/3"}')

    const node = container.querySelector('[data-type="figureDirective"]') as HTMLElement
    expect(node).not.toHaveAttribute("data-width")
  })

  it("takes frame text from directive attrs only, and ghosts a blank field only while selected", async () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { editor } = mount('Overview.\n\n::figure{id="fig1" title="My custom title"}')

    expect(await screen.findByText("My custom title")).toBeInTheDocument()
    expect(screen.queryByPlaceholderText("Add a caption…")).not.toBeInTheDocument()

    editor.commands.setNodeSelection(figurePos(editor))

    expect(await screen.findByPlaceholderText("Add a caption…")).toBeInTheDocument()
  })

  it("keeps a Findings block's headline out of the frame while showing its note", async () => {
    http.route(figureRoute("fig1"), SPEC, 200)
    http.route(
      metaRoute("fig1"),
      {
        title: "Meta title",
        caption: "Meta caption",
        networks: "custom" as const,
        regenerable: false,
        created_at: "2026-09-08T10:00:00Z",
        updated_at: "2026-09-08T10:00:00Z",
      },
      200,
    )

    const { editor } = mount('### Headline\n\nGist.\n\n::figure{id="fig1" title="" subtitle="" caption="Note"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    expect(await screen.findByText("Note")).toBeInTheDocument()
    expect(screen.queryByText("Meta title")).not.toBeInTheDocument()
    expect(screen.queryByText("Meta caption")).not.toBeInTheDocument()
    expect(editorMarkdown(editor)).toContain('title="" subtitle="" caption="Note"')
  })

  it("never offers an editing surface or a pill in a read-only document, even selected", async () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { editor } = mount('::figure{id="fig1"}', false)
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(figurePos(editor))

    expect(screen.queryByPlaceholderText("Add a caption…")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("title")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
  })

  it("writes a typed ghost field into node attrs and round trips through editorMarkdown", async () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { editor } = mount('Overview.\n\n::figure{id="fig1"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(figurePos(editor))
    const caption = await screen.findByLabelText("caption")
    await userEvent.type(caption, "My caption")

    await waitFor(() => {
      let attrs: Record<string, unknown> | undefined
      editor.state.doc.descendants((node) => {
        if (node.type.name === "figureDirective") attrs = node.attrs
      })
      expect(attrs?.caption).toBe("My caption")
    })
    expect(editorMarkdown(editor)).toContain('caption="My caption"')
  })
})
