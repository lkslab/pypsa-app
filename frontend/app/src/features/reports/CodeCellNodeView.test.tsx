/**
 * The code cell node view, mounted through a real editor so the factory's
 * cell/plain split is exercised, wrapped in `CellRunProvider` so it binds
 * outputs the way `ReportEditor` mounts it for real. `stubFetch` routes the
 * outputs endpoint through the shared query harness.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { EditorContent } from "@tiptap/react"
import { beforeEach, describe, expect, it } from "vitest"
import { apiRequests, renderApp, routeAuth, stubFetch, type FetchStub } from "@/test/query-harness"
import { cellHash } from "./cell-bindings"
import { CellRunProvider } from "./cell-run"
import { CELL_LANGUAGE } from "./doc/code-block"
import { editorMarkdown, newReportEditor } from "./doc/editor"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

const REPORT_ID = "r1"
const OUTPUTS_ROUTE = `/api/v1/reports/${REPORT_ID}/outputs`

let http: FetchStub

function mount(markdown: string, editable = true) {
  const editor = newReportEditor({ content: markdown, editable })
  const utils = renderApp(
    <CellRunProvider reportId={REPORT_ID} editor={editor} flush={() => Promise.resolve(true)}>
      <EditorContent editor={editor} />
    </CellRunProvider>,
    { stub: http },
  )
  return { editor, ...utils }
}

const cells = (container: HTMLElement) => [
  ...container.querySelectorAll<HTMLElement>('[data-type="codeCell"]'),
]

/** The margin ordinal, the cell's first child. */
const ordinal = (cell: HTMLElement) => cell.firstElementChild?.textContent

const outputSlot = (cell: HTMLElement) =>
  cell.querySelector('[data-slot="cell-output"]') as HTMLElement

/** Position of the nth (0-indexed) top-level `{python}` cell, for driving a
 *  `NodeSelection` the way clicking the cell would. */
function cellPos(editor: ReturnType<typeof newReportEditor>, index = 0): number {
  let seen = 0
  let found: number | undefined
  editor.state.doc.forEach((node, pos) => {
    if (node.type.name === "codeBlock" && node.attrs.language === CELL_LANGUAGE) {
      if (seen === index) found = pos
      seen += 1
    }
  })
  if (found === undefined) throw new Error("no cell found")
  return found
}

beforeEach(() => {
  http = stubFetch()
})

describe("CodeCellNodeView", () => {
  it("mounts a cell with the python tag, no state and ordinal 1", async () => {
    http.route(OUTPUTS_ROUTE, { cells: [], run: null })
    const { container } = mount("```{python}\nx = 1\n```")

    await waitFor(() => expect(cells(container)).toHaveLength(1))
    const [cell] = cells(container)
    expect(cell.dataset.cellState).toBe("none")
    expect(screen.getByText("python")).toBeTruthy()
    expect(ordinal(cell)).toBe("1")
    expect(outputSlot(cell).childNodes).toHaveLength(0)
  })

  it("leaves a plain python fence as the stock pre > code", () => {
    http.route(OUTPUTS_ROUTE, { cells: [], run: null })
    const { container } = mount("```python\nx = 1\n```")

    expect(cells(container)).toHaveLength(0)
    expect(container.querySelector("pre > code")?.textContent).toBe("x = 1")
  })

  it("numbers cells past a plain fence between them", async () => {
    http.route(OUTPUTS_ROUTE, { cells: [], run: null })
    const { container } = mount(
      "```{python}\na = 1\n```\n\n```python\nb = 2\n```\n\n```{python}\nc = 3\n```",
    )

    await waitFor(() => expect(cells(container).map(ordinal)).toEqual(["1", "2"]))
  })

  it("gives a {python} fence nested in a blockquote no cell chrome and doesn't shift later ordinals", async () => {
    http.route(OUTPUTS_ROUTE, { cells: [], run: null })
    const md = "> ```{python}\n> nested = 1\n> ```\n\n```{python}\nc = 1\n```"
    const { container } = mount(md)

    // Only the top-level fence becomes a cell; the backend's line-scanning
    // `extract_cells` can't see inside a blockquote either, so a nested fence
    // must not claim ordinal 1 or shift the real cell's ordinal.
    await waitFor(() => expect(cells(container)).toHaveLength(1))
    const [cell] = cells(container)
    expect(ordinal(cell)).toBe("1")
    expect(cell.textContent).toContain("c = 1")
    expect(container.querySelector("blockquote pre > code")?.textContent).toBe("nested = 1")
    expect(container.querySelector('blockquote [data-type="codeCell"]')).toBeNull()
  })

  it("renumbers when a cell is inserted above", async () => {
    http.route(OUTPUTS_ROUTE, { cells: [], run: null })
    const { container, editor } = mount("```{python}\nx = 1\n```")
    await waitFor(() => expect(cells(container)).toHaveLength(1))

    editor.commands.insertContentAt(0, {
      type: "codeBlock",
      attrs: { language: CELL_LANGUAGE },
      content: [{ type: "text", text: "y = 2" }],
    })

    await waitFor(() => expect(cells(container).map(ordinal)).toEqual(["1", "2"]))
    expect(cells(container)[1].textContent).toContain("x = 1")
  })

  it("drops and restores the cell chrome as the language flips", async () => {
    http.route(OUTPUTS_ROUTE, { cells: [], run: null })
    const { container, editor } = mount("```{python}\nx = 1\n```")
    await waitFor(() => expect(cells(container)).toHaveLength(1))

    editor.chain().setTextSelection(2).updateAttributes("codeBlock", { language: "python" }).run()
    await waitFor(() => expect(cells(container)).toHaveLength(0))
    expect(container.querySelector("pre > code")?.textContent).toBe("x = 1")

    editor
      .chain()
      .setTextSelection(2)
      .updateAttributes("codeBlock", { language: CELL_LANGUAGE })
      .run()
    await waitFor(() => expect(cells(container)).toHaveLength(1))
  })

  it("round-trips a mounted cell byte-identically", async () => {
    http.route(OUTPUTS_ROUTE, { cells: [], run: null })
    const md = "Intro.\n\n```{python}\nx = 1\n```"
    const { container, editor } = mount(md)
    await waitFor(() => expect(cells(container)).toHaveLength(1))

    expect(editorMarkdown(editor)).toBe(md)
  })

  it("shows done and the stream text for a cell whose hash matches a routed sidecar entry", async () => {
    const hash = await cellHash("x = 1")
    http.route(OUTPUTS_ROUTE, {
      cells: [
        { hash, stale: false, outputs: [{ output_type: "stream", name: "stdout", text: "hi\n" }] },
      ],
      run: null,
    })

    const { container } = mount("```{python}\nx = 1\n```")

    await waitFor(() => expect(cells(container)[0].dataset.cellState).toBe("done"))
    expect(screen.getByText("hi")).toBeInTheDocument()
    expect(screen.getByRole("img", { name: "cell state: done" })).toBeInTheDocument()
  })

  it("labels the state dot for a freshly mounted (not yet run) cell", async () => {
    http.route(OUTPUTS_ROUTE, { cells: [], run: null })
    const { container } = mount("```{python}\nx = 1\n```")

    await waitFor(() => expect(cells(container)).toHaveLength(1))
    expect(screen.getByRole("img", { name: "cell state: none" })).toBeInTheDocument()
  })

  it("renders an image/png entry as an img with a data URL", async () => {
    const hash = await cellHash("x = 1")
    http.route(OUTPUTS_ROUTE, {
      cells: [
        {
          hash,
          stale: false,
          outputs: [{ output_type: "display_data", data: { "image/png": "Zm9v" }, metadata: {} }],
        },
      ],
      run: null,
    })

    const { container } = mount("```{python}\nx = 1\n```")

    const img = await waitFor(() => {
      const el = outputSlot(cells(container)[0]).querySelector("img")
      if (!el) throw new Error("no img rendered yet")
      return el
    })
    expect(img.src).toBe("data:image/png;base64,Zm9v")
    expect(img.alt).toBe("Cell output")
  })

  it("renders an image/svg+xml entry as an img with alt text", async () => {
    const hash = await cellHash("x = 1")
    http.route(OUTPUTS_ROUTE, {
      cells: [
        {
          hash,
          stale: false,
          outputs: [
            { output_type: "display_data", data: { "image/svg+xml": "<svg/>" }, metadata: {} },
          ],
        },
      ],
      run: null,
    })

    const { container } = mount("```{python}\nx = 1\n```")

    const img = await waitFor(() => {
      const el = outputSlot(cells(container)[0]).querySelector("img")
      if (!el) throw new Error("no img rendered yet")
      return el
    })
    expect(img.src).toMatch(/^data:image\/svg\+xml;base64,/)
    expect(img.alt).toBe("Cell output")
  })

  it("renders a text/html entry as an iframe with an empty sandbox attribute", async () => {
    const hash = await cellHash("x = 1")
    http.route(OUTPUTS_ROUTE, {
      cells: [
        {
          hash,
          stale: false,
          outputs: [
            { output_type: "execute_result", data: { "text/html": "<b>hi</b>" }, metadata: {} },
          ],
        },
      ],
      run: null,
    })

    const { container } = mount("```{python}\nx = 1\n```")

    const iframe = await waitFor(() => {
      const el = outputSlot(cells(container)[0]).querySelector("iframe")
      if (!el) throw new Error("no iframe rendered yet")
      return el
    })
    expect(iframe).toHaveAttribute("sandbox", "")
  })

  it("shows the stale word and a dimmed output for a mismatched hash carrying a positional entry", async () => {
    http.route(OUTPUTS_ROUTE, {
      cells: [
        {
          hash: "not-the-current-hash",
          stale: false,
          outputs: [{ output_type: "stream", name: "stdout", text: "old\n" }],
        },
      ],
      run: null,
    })

    const { container } = mount("```{python}\nx = 1\n```")

    await waitFor(() => expect(cells(container)[0].dataset.cellState).toBe("stale"))
    const cell = cells(container)[0]
    expect(cell.textContent).toContain("stale")
    const block = outputSlot(cell).firstElementChild as HTMLElement
    expect(block.className).toContain("opacity-60")
    expect(screen.getByRole("img", { name: "cell state: stale" })).toBeInTheDocument()
  })

  it("labels the state dot for a cell whose only output is an error", async () => {
    const hash = await cellHash("x = 1")
    http.route(OUTPUTS_ROUTE, {
      cells: [
        {
          hash,
          stale: false,
          outputs: [
            { output_type: "error", ename: "ValueError", evalue: "boom", traceback: ["boom"] },
          ],
        },
      ],
      run: null,
    })

    const { container } = mount("```{python}\nx = 1\n```")

    await waitFor(() => expect(cells(container)[0].dataset.cellState).toBe("error"))
    expect(screen.getByRole("img", { name: "cell state: error" })).toBeInTheDocument()
  })

  it("still shows outputs in a read-only (editable=false) mount", async () => {
    const hash = await cellHash("x = 1")
    http.route(OUTPUTS_ROUTE, {
      cells: [
        { hash, stale: false, outputs: [{ output_type: "stream", name: "stdout", text: "hi\n" }] },
      ],
      run: null,
    })

    const { container } = mount("```{python}\nx = 1\n```", false)

    await waitFor(() => expect(cells(container)[0].dataset.cellState).toBe("done"))
    expect(screen.getByText("hi")).toBeInTheDocument()
  })

  describe("the selected-cell pill", () => {
    it("shows Run to here and Delete once the cell is selected", async () => {
      http.route(OUTPUTS_ROUTE, { cells: [], run: null })
      const { editor, container } = mount("```{python}\nx = 1\n```")
      await waitFor(() => expect(cells(container)).toHaveLength(1))

      editor.commands.setNodeSelection(cellPos(editor))

      expect(await screen.findByRole("button", { name: "Run to here" })).toBeInTheDocument()
      expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument()
    })

    it("Run to here on the second of two cells posts its own 0-based ordinal as upto", async () => {
      http.route(OUTPUTS_ROUTE, { cells: [], run: null })
      const { editor, container } = mount("```{python}\na = 1\n```\n\n```{python}\nb = 2\n```")
      await waitFor(() => expect(cells(container)).toHaveLength(2))

      http.route(
        `/api/v1/reports/${REPORT_ID}/run`,
        {
          state: "running",
          started: "2026-01-01T00:00:00Z",
          finished: null,
          total: 2,
          index: 0,
          reason: null,
          cancelling: false,
        },
        200,
      )
      editor.commands.setNodeSelection(cellPos(editor, 1))
      await userEvent.click(await screen.findByRole("button", { name: "Run to here" }))

      const runRoute = `/api/v1/reports/${REPORT_ID}/run`
      await waitFor(() => expect(apiRequests(http).some((r) => r.path === runRoute)).toBe(true))
      const request = apiRequests(http).find((r) => r.path === runRoute)
      expect(request?.method).toBe("POST")
      expect(request?.body).toEqual({ upto: 1 })
    })

    it("disables Run to here while a run is already in progress", async () => {
      http.route(OUTPUTS_ROUTE, {
        cells: [],
        run: {
          state: "running",
          started: "2026-01-01T00:00:00Z",
          finished: null,
          total: 1,
          index: 0,
          reason: null,
          cancelling: false,
        },
      })
      const { editor, container } = mount("```{python}\nx = 1\n```")
      await waitFor(() => expect(cells(container)).toHaveLength(1))

      editor.commands.setNodeSelection(cellPos(editor))

      expect(await screen.findByRole("button", { name: "Run to here" })).toBeDisabled()
    })

    it("disables Run to here when the deployment has code execution off", async () => {
      routeAuth(http, { version: { exec_enabled: false } })
      http.route(OUTPUTS_ROUTE, { cells: [], run: null })
      const { editor, container } = mount("```{python}\nx = 1\n```")
      await waitFor(() => expect(cells(container)).toHaveLength(1))

      editor.commands.setNodeSelection(cellPos(editor))

      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Run to here" })).toBeDisabled(),
      )
    })

    it("deletes the cell node when Delete is clicked", async () => {
      http.route(OUTPUTS_ROUTE, { cells: [], run: null })
      const { editor, container } = mount("```{python}\nx = 1\n```")
      await waitFor(() => expect(cells(container)).toHaveLength(1))

      editor.commands.setNodeSelection(cellPos(editor))
      await userEvent.click(await screen.findByRole("button", { name: "Delete" }))

      await waitFor(() => expect(cells(container)).toHaveLength(0))
    })

    it("never shows the pill in a read-only document, even selected", async () => {
      http.route(OUTPUTS_ROUTE, { cells: [], run: null })
      const { editor, container } = mount("```{python}\nx = 1\n```", false)
      await waitFor(() => expect(cells(container)).toHaveLength(1))

      editor.commands.setNodeSelection(cellPos(editor))

      expect(screen.queryByRole("button", { name: "Run to here" })).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
    })
  })
})
