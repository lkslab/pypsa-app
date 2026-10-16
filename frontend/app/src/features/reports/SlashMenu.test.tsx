/**
 * The `/`-triggered block menu, exercised on a real (mounted) editor. Typing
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
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { PlotKindsResponse } from "@/lib/api/client"
import { queryClient } from "@/lib/api/query-client"
import { stubFetch, type FetchStub } from "@/test/query-harness"
import { useDialogStore } from "@/stores/dialogs"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { requestNewChat } from "@/features/assistant"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { PlotDataProvider } from "./plot-data"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

vi.mock("@/features/assistant", () => ({ requestNewChat: vi.fn() }))

let editor: Editor

function Harness() {
  const [instance] = useState(() => newReportEditor({ content: "", editable: true, slashMenu: true }))
  useEffect(() => {
    editor = instance
    return () => instance.destroy()
  }, [instance])
  return (
    <QueryClientProvider client={queryClient}>
      <PlotDataProvider>
        <div className="report-doc">
          <EditorContent editor={instance} />
        </div>
      </PlotDataProvider>
    </QueryClientProvider>
  )
}

const setup = () => render(<Harness />)

const DIRECTIVE = `::chart{source="statistics" networks='["a.record"]'}`
const PROJECT_ID = "p1"

const PLOT_KINDS: PlotKindsResponse = {
  kinds: [
    {
      name: "installed_capacity",
      title: "Installed capacity",
      needs_results: false,
      chart_types: ["bar"],
      default_chart: "bar",
      params: [],
      frame_defaults: { title: "installed capacity default title", subtitle: null, unit: "MW" },
    },
  ],
}

/** Types `/` through the editor's own transaction API, the suggestion plugin
 *  recomputes its match on every transaction regardless of how it was
 *  produced, so this opens the popup the same way a keystroke would. No
 *  `.focus()` chained in front, `shouldShow` must resolve the current block
 *  off the transaction the suggestion plugin itself is reacting to, not
 *  `editor.state` (which, inside a plugin's own `apply`, is still the state
 *  *before* this transaction), a leading `.focus()` used to paper over that
 *  by dispatching a first, separate transaction that brought `editor.state`
 *  up to date before the one that actually typed `/` ran. */
const openMenu = () => {
  editor.commands.insertContent("/")
  return screen.findByRole("listbox", { name: "Insert block" })
}

let http: FetchStub

beforeEach(() => {
  useWorkspaceLayout.setState({ chat: false })
  // Only the Chart tests mount a real plotDirective node view, which needs a fetch stub so
  // its own network/render hooks resolve instead of hitting a real fetch; harmless elsewhere,
  // since no other test inserts a node that fetches. Routed unconditionally (not just when
  // `seedCaches` warms the query cache too), since `usePlotKinds` fires its own request the
  // moment the node view mounts with a cold cache.
  http = stubFetch()
  http.route("/api/v1/plots/kinds", PLOT_KINDS)
})

afterEach(() => {
  queryClient.clear()
  useTabStore.setState({ projects: {}, activeProjectId: null })
  useDialogStore.setState({ open: null })
  vi.clearAllMocks()
})

describe("SlashMenu", () => {
  it("shows the ten items for a bare /", async () => {
    setup()
    await openMenu()

    const options = screen.getAllByRole("option")
    expect(options).toHaveLength(10)
    for (const label of [
      "Heading",
      "Subheading",
      "List",
      "Callout",
      "Divider",
      "Row",
      "Chart",
      "Code cell",
      "Figure",
      "Ask the assistant",
    ]) {
      expect(screen.getByRole("option", { name: label })).toBeTruthy()
    }
  })

  it("shows no menu for text that isn't a bare slash", async () => {
    setup()
    editor.commands.insertContent("hello")

    expect(screen.queryByRole("listbox")).toBeNull()
  })

  it("stays open and filters as the query keeps typing, without a leading focus() transaction", async () => {
    setup()
    await openMenu()

    // "allo" matches only Callout among the eight labels ("c" alone would also match Chart).
    editor.commands.insertContent("allo")

    await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(1))
    expect(screen.getByRole("option", { name: "Callout" })).toBeTruthy()
  })

  it("picking Divider inserts one and serializes to ---", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Divider" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editorMarkdown(editor)).toContain("---")
  })

  it("picking Code cell inserts an empty python code cell", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Code cell" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editorMarkdown(editor)).toBe("```{python}\n\n```")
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

  it("picking Chart with no active project does nothing", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Chart" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("picking Chart opens the insertChart dialog, whose insert writes a ::chart node", async () => {
    useTabStore.setState({ activeProjectId: PROJECT_ID })
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Chart" }))

    await waitFor(() => expect(useDialogStore.getState().open?.kind).toBe("insertChart"))
    const request = useDialogStore.getState().open
    if (request?.kind !== "insertChart") throw new Error("expected an insertChart request")
    expect(request.projectId).toBe(PROJECT_ID)

    // Re-resolved at apply time, so a doc replace while the dialog was open is survived.
    editor.commands.setContent("Some other paragraph", { contentType: "markdown", emitUpdate: false })
    expect(() => request.insert(DIRECTIVE)).not.toThrow()
    expect(editorMarkdown(editor)).toContain(DIRECTIVE)
  })

  it("picking Figure with no active project does nothing", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Figure" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("picking Figure opens the insertFigure dialog, whose insert re-resolves the block fresh, surviving a doc replace while the dialog was open", async () => {
    useTabStore.setState({ activeProjectId: PROJECT_ID })
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Figure" }))

    await waitFor(() => expect(useDialogStore.getState().open?.kind).toBe("insertFigure"))
    const request = useDialogStore.getState().open
    if (request?.kind !== "insertFigure") throw new Error("expected an insertFigure request")
    expect(request.projectId).toBe(PROJECT_ID)

    // Mirrors `use-report-doc.ts`'s save-conflict path, which calls
    // `setContent` on this same live editor while a dialog awaiting a pick
    // (a fetch, a user filtering) is still open above it. A range captured
    // back when the item was picked would now point at a doc that no longer
    // exists in that shape; `insert` has to re-resolve fresh instead.
    editor.commands.setContent("Some other paragraph", { contentType: "markdown", emitUpdate: false })
    expect(() => request.insert("fig-1")).not.toThrow()
    expect(editorMarkdown(editor)).toContain('::figure{id="fig-1"}')
  })

  it("picking Ask the assistant requests a new chat for the active project, with no prefill", async () => {
    useTabStore.setState({ activeProjectId: PROJECT_ID })
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Ask the assistant" }))

    await waitFor(() => expect(requestNewChat).toHaveBeenCalledWith(PROJECT_ID))
    expect(editor.getText()).toBe("")
  })

  it("picking Ask the assistant with no active project requests nothing", async () => {
    setup()
    await openMenu()
    await userEvent.click(screen.getByRole("option", { name: "Ask the assistant" }))

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(requestNewChat).not.toHaveBeenCalled()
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
