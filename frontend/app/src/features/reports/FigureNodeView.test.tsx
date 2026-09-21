/**
 * `figureDirective`'s React node view, mounted through a real Tiptap editor
 * (`EditorContent`) the same way `PlotNodeView.test.tsx` does — this also
 * probes that `ReportProjectContext` reaches a node view portaled outside the
 * provider's own DOM subtree the way `PlotDataProvider`'s context does for a
 * plot node (see that file's doc comment). echarts is mocked the same way
 * `EChart.test.tsx` does it, since jsdom cannot render a real chart.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { EditorContent } from "@tiptap/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { FigureSpec } from "@/components/chart"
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

/** References a dataset that isn't in `datasets` — `bindFigure` throws on
 * this shape, the same failure mode `FigureCard.test.tsx`'s `BAD_SPEC`
 * exercises for an assistant-authored figure. */
const BAD_SPEC: FigureSpec = {
  version: 1,
  option: { dataset: [{ id: "missing" }], series: [] },
  datasets: {},
}

function figureRoute(figureId: string) {
  return `/api/v1/projects/${PROJECT_ID}/figures/${figureId}/figure.json`
}

function mount(markdown: string, editable = true) {
  const editor = newReportEditor({ content: markdown, editable })
  const qc = testQueryClient()
  const utils = render(
    <QueryClientProvider client={qc}>
      <ReportProjectContext.Provider value={PROJECT_ID}>
        <EditorContent editor={editor} />
      </ReportProjectContext.Provider>
    </QueryClientProvider>,
  )
  return { editor, ...utils }
}

/** No `ReportProjectContext` provider at all — the defensive case a node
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

    // A leading paragraph keeps the sole atom node below from auto-selecting
    // (see `PlotNodeView.test.tsx`'s matching comment) — selected would
    // render the title as an editable input instead of the static text this
    // test means to check.
    mount('Overview.\n\n::figure{id="fig1" title="My custom title"}')

    // The figure query retries a non-404 once, with a second of backoff
    // first — same rule `useProjectDiff` uses (see `ChangesTab.test.tsx`'s
    // matching comment).
    expect(await screen.findByText("Could not load this figure.", {}, { timeout: 3000 })).toBeInTheDocument()
    // The frame's own text is directive-attr-only and independent of the
    // fetch — a failed load doesn't take it down too.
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

  it("shows Regenerate, disabled, with the assistant-tools tooltip, in place of Parameters", async () => {
    http.route(figureRoute("fig1"), SPEC, 200)

    const { editor } = mount('Overview.\n\n::figure{id="fig1"}')
    await waitFor(() => expect(init).toHaveBeenCalled())

    editor.commands.setNodeSelection(figurePos(editor))
    const regenerate = await screen.findByRole("button", { name: "Regenerate" })
    expect(regenerate).toHaveAttribute("aria-disabled", "true")
    expect(screen.queryByRole("button", { name: "Parameters" })).not.toBeInTheDocument()

    await userEvent.hover(regenerate)
    expect(await screen.findByText("regeneration arrives with the assistant tools")).toBeInTheDocument()
  })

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
