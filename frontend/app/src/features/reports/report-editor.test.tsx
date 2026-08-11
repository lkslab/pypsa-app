/**
 * The editor's contract with the document: text in, parsed content out, and
 * inbound resets only when the content did not originate here.
 *
 * CM6 measures the DOM, which jsdom does not do, so these target state and
 * wiring. Rendering is the pptr harness's job.
 */
import { createRef } from "react"
import { render, waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { undo } from "@codemirror/commands"
import type { EditorView } from "@codemirror/view"
import type { ChartBlock, ReportContent } from "./blocks"
import { serializeDocument } from "./document"
import { ReportEditor, type ReportEditorHandle } from "./ReportEditor"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

const content = (): ReportContent => ({
  version: 2,
  sections: [
    { id: "s1", title: "Capacity", blocks: [{ type: "text", id: "t1", text: "Coal.", width: 1 }] },
  ],
})

const editorView = () => (globalThis as Record<string, unknown>).__reportEditorView as EditorView

/** Comfortably past the editor's parse debounce. */
const PARSE_SETTLE = 600

describe("ReportEditor", () => {
  it("mounts with the serialized document", () => {
    render(
      <ReportEditor networkIds={["n1"]} content={content()} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />,
    )
    expect(document.querySelector(".cm-content")?.textContent).toContain("## Capacity")
  })

  it("parses an edit into update, debounced, once", async () => {
    const update = vi.fn()
    render(
      <ReportEditor networkIds={["n1"]} content={content()} update={update} mode="source" onEditBlock={vi.fn()} />,
    )
    const editor = editorView()
    editor.dispatch({ changes: { from: editor.state.doc.length, insert: "More.\n" } })
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 2000 })
    const next = update.mock.calls[0][0](content())
    expect(serializeDocument(next)).toContain("More.")
  })

  it("adopts an inbound content change it did not produce", async () => {
    const { rerender } = render(
      <ReportEditor networkIds={["n1"]} content={content()} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />,
    )
    const adopted: ReportContent = { version: 2, sections: [{ id: "x", title: "Theirs", blocks: [] }] }
    rerender(
      <ReportEditor networkIds={["n1"]} content={adopted} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />,
    )
    await waitFor(() => expect(document.querySelector(".cm-content")?.textContent).toContain("## Theirs"))
  })

  it("adopts without arming a parse or an undo back into the refused text", async () => {
    const update = vi.fn()
    const { rerender } = render(
      <ReportEditor networkIds={["n1"]} content={content()} update={update} mode="source" onEditBlock={vi.fn()} />,
    )
    const editor = editorView()
    editor.dispatch({ changes: { from: editor.state.doc.length, insert: "Ours.\n" } })

    const adopted: ReportContent = { version: 2, sections: [{ id: "x", title: "Theirs", blocks: [] }] }
    rerender(
      <ReportEditor networkIds={["n1"]} content={adopted} update={update} mode="source" onEditBlock={vi.fn()} />,
    )
    expect(editor.state.doc.toString()).toContain("## Theirs")

    // The parse the rejected keystrokes armed must be gone, or the app PUTs a
    // round-trip of the document it just adopted.
    await new Promise((r) => setTimeout(r, PARSE_SETTLE))
    expect(update).not.toHaveBeenCalled()

    undo({ state: editor.state, dispatch: (t) => editor.dispatch(t) })
    expect(editor.state.doc.toString()).not.toContain("Ours.")
  })

  it("flushes a pending parse when it unmounts", () => {
    const update = vi.fn()
    const { unmount } = render(
      <ReportEditor networkIds={["n1"]} content={content()} update={update} mode="source" onEditBlock={vi.fn()} />,
    )
    const editor = editorView()
    editor.dispatch({ changes: { from: editor.state.doc.length, insert: "\nRushed.\n" } })
    unmount()

    expect(update).toHaveBeenCalledTimes(1)
    expect(serializeDocument(update.mock.calls[0][0](content()))).toContain("Rushed.")
  })

  it("jumps the caret to a section heading", async () => {
    const ref = { current: null } as React.RefObject<import("./ReportEditor").ReportEditorHandle | null>
    const two: ReportContent = {
      version: 2,
      sections: [
        { id: "a", title: "First", blocks: [{ type: "text", id: "t1", text: "One.", width: 1 }] },
        { id: "b", title: "Second", blocks: [] },
      ],
    }
    render(
      <ReportEditor ref={ref} networkIds={["n1"]} content={two} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />,
    )
    ref.current?.jumpToSection(1)
    const editor = editorView()
    await waitFor(() =>
      expect(editor.state.doc.lineAt(editor.state.selection.main.head).text).toBe("## Second"),
    )
  })

  it("jumps past the untitled leading section the rail also lists", async () => {
    const ref = createRef<ReportEditorHandle>()
    const lead: ReportContent = {
      version: 2,
      sections: [
        { id: "a", title: "", blocks: [{ type: "text", id: "t1", text: "Preamble.", width: 1 }] },
        { id: "b", title: "First", blocks: [{ type: "text", id: "t2", text: "One.", width: 1 }] },
      ],
    }
    render(
      <ReportEditor ref={ref} networkIds={["n1"]} content={lead} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />,
    )
    const editor = editorView()
    // The rail's entry 1 is the first heading, not the second one.
    ref.current!.jumpToSection(1)
    await waitFor(() =>
      expect(editor.state.doc.lineAt(editor.state.selection.main.head).text).toBe("## First"),
    )
    // Entry 0 has no heading of its own, so it is the document's start.
    ref.current!.jumpToSection(0)
    await waitFor(() => expect(editor.state.selection.main.head).toBe(0))
  })

  it("replaceBlock swaps one fence in place", async () => {
    const chart: ChartBlock = {
      type: "chart",
      id: "b1",
      title: "",
      statistic: "capex",
      viz: "bar",
      width: 0.5,
      parameters: {},
    }
    const withChart: ReportContent = {
      version: 2,
      sections: [{ id: "s1", title: "A", blocks: [chart] }],
    }
    const ref = createRef<ReportEditorHandle>()
    render(
      <ReportEditor
        ref={ref}
        networkIds={["n1"]}
        content={withChart}
        update={vi.fn()}
        mode="source"
        onEditBlock={vi.fn()}
      />,
    )
    expect(editorView().state.doc.toString()).toContain("viz: bar")

    ref.current!.replaceBlock({ ...chart, viz: "line" })
    await waitFor(() => expect(editorView().state.doc.toString()).toContain("viz: line"))
    expect(editorView().state.doc.toString()).not.toContain("viz: bar")
  })
})
