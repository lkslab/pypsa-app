/** The chip keeps the source's line breaks in the DOM, so its pre-wrap must be important to override the node-view wrapper's `white-space: normal`. */
import { render, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { describe, expect, it } from "vitest"
import { newReportEditor } from "./editor"

describe("opaque block chip", () => {
  it("shows multi-line source with its newlines and an important pre-wrap class", async () => {
    const comment = "<!-- reviewer note:\nspans three lines\n-->"
    const container = ":::note\nA container the editor cannot type.\n:::"
    const editor = newReportEditor({ content: `${comment}\n\n${container}`, editable: true })
    const { container: dom } = render(<EditorContent editor={editor} />)
    await waitFor(() => expect(dom.querySelectorAll('[data-type="opaqueBlock"]').length).toBe(2))
    const chips = [...dom.querySelectorAll<HTMLElement>('[data-type="opaqueBlock"]')]
    expect(chips.map((c) => c.textContent)).toEqual([comment, container])
    // jsdom has no Tailwind, so check the class that must win over the wrapper's inline `white-space: normal`.
    for (const chip of chips) expect(chip.classList).toContain("whitespace-pre-wrap!")
    editor.destroy()
  })
})
