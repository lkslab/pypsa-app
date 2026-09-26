/**
 * The code cell node view, mounted through a real Tiptap editor (`EditorContent`) the way
 * `FigureNodeView.test.tsx` does, so the factory's cell/plain split is what gets tested.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { describe, expect, it } from "vitest"
import { testQueryClient } from "@/test/query-harness"
import { CELL_LANGUAGE } from "./doc/code-block"
import { editorMarkdown, newReportEditor } from "./doc/editor"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

function mount(markdown: string) {
  const editor = newReportEditor({ content: markdown, editable: true })
  const utils = render(
    <QueryClientProvider client={testQueryClient()}>
      <EditorContent editor={editor} />
    </QueryClientProvider>,
  )
  return { editor, ...utils }
}

const cells = (container: HTMLElement) => [...container.querySelectorAll<HTMLElement>('[data-type="codeCell"]')]

/** The margin ordinal, the cell's first child. */
const ordinal = (cell: HTMLElement) => cell.firstElementChild?.textContent

describe("CodeCellNodeView", () => {
  it("mounts a cell with the python tag, no state and ordinal 1", async () => {
    const { container } = mount("```{python}\nx = 1\n```")

    await waitFor(() => expect(cells(container)).toHaveLength(1))
    const [cell] = cells(container)
    expect(cell.dataset.cellState).toBe("none")
    expect(screen.getByText("python")).toBeTruthy()
    expect(ordinal(cell)).toBe("1")
    expect(cell.querySelector('[data-slot="cell-output"]')?.childNodes).toHaveLength(0)
  })

  it("leaves a plain python fence as the stock pre > code", () => {
    const { container } = mount("```python\nx = 1\n```")

    expect(cells(container)).toHaveLength(0)
    expect(container.querySelector("pre > code")?.textContent).toBe("x = 1")
  })

  it("numbers cells past a plain fence between them", async () => {
    const { container } = mount("```{python}\na = 1\n```\n\n```python\nb = 2\n```\n\n```{python}\nc = 3\n```")

    await waitFor(() => expect(cells(container).map(ordinal)).toEqual(["1", "2"]))
  })

  it("renumbers when a cell is inserted above", async () => {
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
    const { container, editor } = mount("```{python}\nx = 1\n```")
    await waitFor(() => expect(cells(container)).toHaveLength(1))

    editor.chain().setTextSelection(2).updateAttributes("codeBlock", { language: "python" }).run()
    await waitFor(() => expect(cells(container)).toHaveLength(0))
    expect(container.querySelector("pre > code")?.textContent).toBe("x = 1")

    editor.chain().setTextSelection(2).updateAttributes("codeBlock", { language: CELL_LANGUAGE }).run()
    await waitFor(() => expect(cells(container)).toHaveLength(1))
  })

  it("round-trips a mounted cell byte-identically", async () => {
    const md = "Intro.\n\n```{python}\nx = 1\n```"
    const { container, editor } = mount(md)
    await waitFor(() => expect(cells(container)).toHaveLength(1))

    expect(editorMarkdown(editor)).toBe(md)
  })
})
