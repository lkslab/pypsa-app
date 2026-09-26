/** Code block highlighting on the rendered DOM, grammars load for real so assertions wait. */
import { render, waitFor } from "@testing-library/react"
import { Plugin, PluginKey } from "@tiptap/pm/state"
import { EditorContent } from "@tiptap/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, describe, expect, it, vi } from "vitest"
import { testQueryClient } from "@/test/query-harness"
import { newReportEditor } from "./editor"
import { highlightLanguage } from "./highlight"

const STYLED = 'pre span[style*="--shiki-dark"]'

function mount(markdown: string) {
  const editor = newReportEditor({ content: markdown, editable: true })
  const utils = render(
    <QueryClientProvider client={testQueryClient()}>
      <EditorContent editor={editor} />
    </QueryClientProvider>,
  )
  return { editor, ...utils }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe("highlightLanguage", () => {
  it.each([
    ["{python}", "python"],
    ["{python} echo=false", "python"],
    ["Python", "python"],
    ["", null],
    [null, null],
  ])("%j gives %j", (language, expected) => {
    expect(highlightLanguage(language)).toBe(expected)
  })
})

describe("CodeHighlight", () => {
  it("highlights a python block", async () => {
    const { container, editor } = mount('```python\nprint("hi")\n```')

    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())
    editor.destroy()
  })

  it("highlights a code cell the same way", async () => {
    const { container, editor } = mount('```{python}\nprint("hi")\n```')

    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())
    editor.destroy()
  })

  it("leaves an unknown language plain without logging", async () => {
    const error = vi.spyOn(console, "error")
    const { container, editor } = mount("```nosuchlang\nx = 1\n```")

    // A known block in the same doc proves the refresh ran for the unknown one too.
    editor.commands.insertContentAt(editor.state.doc.content.size, {
      type: "codeBlock",
      attrs: { language: "python" },
      content: [{ type: "text", text: "x = 1" }],
    })
    await waitFor(() => expect(container.querySelectorAll(STYLED).length).toBeGreaterThan(0))
    expect(container.querySelector('pre:first-of-type span[style*="--shiki"]')).toBeNull()
    expect(error).not.toHaveBeenCalled()
    editor.destroy()
  })

  it("highlights after a reconfigure re-creates the plugin view before the grammar loads", async () => {
    const { container, editor } = mount("```rust\nfn main() {}\n```")

    editor.registerPlugin(new Plugin({ key: new PluginKey("reconfigure") }))

    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())
    editor.destroy()
  })

  it("highlights text appended to a highlighted block", async () => {
    const { container, editor } = mount("```python\nx = 1\n```")
    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())

    const end = editor.state.doc.firstChild!.nodeSize - 1
    editor.commands.insertContentAt(end, { type: "text", text: "\nimport os" })

    await waitFor(() => {
      const spans = [...container.querySelectorAll(STYLED)]
      expect(spans.some((span) => span.textContent === "import")).toBe(true)
    })
    editor.destroy()
  })
})
