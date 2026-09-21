/**
 * The `/`-triggered block menu, exercised on a real (mounted) editor: typing
 * `/` opens it only because `insertContent` runs a genuine transaction the
 * suggestion plugin's own state watches, the same seam `use-report-doc.test.tsx`
 * uses to drive edits. ProseMirror measures the DOM, which jsdom does not do,
 * so `Range` gets the same stubs the other report tests carry.
 */
import { useEffect, useState } from "react"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { Editor } from "@tiptap/core"
import { EditorContent } from "@tiptap/react"
import { beforeEach, describe, expect, it } from "vitest"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { editorMarkdown, newReportEditor } from "./doc/editor"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let editor: Editor

function Harness() {
  const [instance] = useState(() => newReportEditor({ content: "", editable: true, slashMenu: true }))
  useEffect(() => {
    editor = instance
    return () => instance.destroy()
  }, [instance])
  return (
    <div className="report-doc">
      <EditorContent editor={instance} />
    </div>
  )
}

const setup = () => render(<Harness />)

/** Types "/" through the editor's own transaction API — the suggestion plugin
 *  recomputes its match on every transaction regardless of how it was
 *  produced, so this opens the popup the same way a keystroke would. */
const openMenu = () => {
  editor.chain().focus().insertContent("/").run()
  return screen.findByRole("listbox", { name: "Insert block" })
}

beforeEach(() => {
  useWorkspaceLayout.setState({ chat: false })
})

describe("SlashMenu", () => {
  it("shows the seven items for a bare /", async () => {
    setup()
    await openMenu()

    const options = screen.getAllByRole("option")
    expect(options).toHaveLength(7)
    for (const label of [
      "Heading",
      "Subheading",
      "List",
      "Callout",
      "Divider",
      "Row",
      "Ask the assistant",
    ]) {
      expect(screen.getByRole("option", { name: label })).toBeTruthy()
    }
  })

  it("shows no menu for text that isn't a bare slash", async () => {
    setup()
    editor.chain().focus().insertContent("hello").run()

    expect(screen.queryByRole("listbox")).toBeNull()
  })

  it("picking Divider inserts one and serializes to ---", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Divider" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editorMarkdown(editor)).toContain("---")
  })

  it("picking Row inserts a two-column row", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Row" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    const row = editor.getJSON().content?.find((node) => node.type === "rowContainer")
    expect(row?.content).toHaveLength(2)
    expect(row?.content?.every((child) => child.type === "paragraph")).toBe(true)
  })

  it("picking Ask the assistant opens the workspace chat panel, with no prefill", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Ask the assistant" }))

    await waitFor(() => expect(useWorkspaceLayout.getState().chat).toBe(true))
    expect(editor.getText()).toBe("")
  })

  it("picking Heading turns the block into an H2", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Heading" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editor.getJSON().content?.[0]).toMatchObject({ type: "heading", attrs: { level: 2 } })
  })

  it("picking Subheading turns the block into an H3", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Subheading" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editor.getJSON().content?.[0]).toMatchObject({ type: "heading", attrs: { level: 3 } })
  })

  it("picking List turns the block into a bullet list", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "List" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editor.getJSON().content?.[0]).toMatchObject({ type: "bulletList" })
  })

  it("picking Callout wraps the block in a note callout", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Callout" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editor.getJSON().content?.[0]).toMatchObject({ type: "calloutNode", attrs: { kind: "note" } })
  })
})
