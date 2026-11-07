/**
 * The floating table of contents, built from the editor's own heading nodes,
 * kept live across edits, absent with none. `Range` gets the same jsdom
 * stubs the other report tests carry, ProseMirror measures the DOM.
 */
import { useEffect, useState } from "react"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { Editor } from "@tiptap/core"
import { EditorContent } from "@tiptap/react"
import { describe, expect, it, vi } from "vitest"
import { newReportEditor } from "./doc/editor"
import { Toc } from "./Toc"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let editor: Editor

function Harness({ content }: { content: string }) {
  const [instance] = useState(() => newReportEditor({ content, editable: true }))
  useEffect(() => {
    editor = instance
    return () => instance.destroy()
  }, [instance])
  return (
    <div className="report-doc">
      <EditorContent editor={instance} />
      <Toc editor={instance} />
    </div>
  )
}

describe("Toc", () => {
  it("lists the document's H2/H3 headings and jumps to one on click", async () => {
    render(<Harness content={"## Section One\n\nBody.\n\n### Sub\n\nMore."} />)

    expect(await screen.findByRole("navigation", { name: "Table of contents" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "Section One" })).toBeTruthy()
    const sub = screen.getByRole("button", { name: "Sub" })

    const scrollIntoView = vi.spyOn(HTMLElement.prototype, "scrollIntoView")
    await userEvent.click(sub)
    expect(scrollIntoView).toHaveBeenCalled()
  })

  it("stays in step with edits — a heading typed in adds an entry", async () => {
    render(<Harness content={"## Only"} />)
    expect(await screen.findByRole("button", { name: "Only" })).toBeTruthy()

    editor
      .chain()
      .insertContentAt(editor.state.doc.content.size, {
        type: "heading",
        attrs: { level: 2 },
        content: [{ type: "text", text: "Added" }],
      })
      .run()

    expect(await screen.findByRole("button", { name: "Added" })).toBeTruthy()
  })

  it("refreshes after a non-emitting setContent (conflict adoption), not just a normal edit", async () => {
    render(<Harness content={"## Only"} />)
    expect(await screen.findByRole("button", { name: "Only" })).toBeTruthy()

    // `use-report-doc.ts` replaces the doc this way when a save 409s and the
    // server's copy is adopted, it deliberately does not emit `update` (so
    // it doesn't arm another save), but the toc still has to notice the doc
    // underneath it changed.
    editor.commands.setContent("## Theirs", { contentType: "markdown", emitUpdate: false })

    expect(await screen.findByRole("button", { name: "Theirs" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Only" })).toBeNull()
  })

  it("is absent when the document carries no headings", () => {
    render(<Harness content="Just a paragraph." />)

    expect(screen.queryByRole("navigation")).toBeNull()
  })

  it("ignores H1/H4+ - the page contract only ever puts H2/H3 in the body", async () => {
    render(<Harness content={"# Title\n\n#### Detail"} />)

    // Neither H1 nor H4 gets a toc entry, so the toc itself has nothing to show.
    expect(screen.queryByRole("navigation")).toBeNull()
  })
})
