/**
 * The registry itself: register/unregister, the focus-once flip, the
 * editability-change notify, split-group targeting, and
 * `useInsertTarget`'s registered/editable/focused-tab gates. Runs against a
 * real `newReportEditor`, so the insert exercises the editor's own markdown
 * pipeline too, not just the registry's bookkeeping.
 */
import { act, renderHook } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { Editor } from "@tiptap/core"
import { useTabStore } from "@/workspace"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { registerReportEditor, touchReportEditors, useInsertTarget } from "./report-editors"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

const PROJECT = "p1"
const REPORT_ID = "r1"
const GROUP_ID = "g1"
const DIRECTIVE = `::chart{source="statistics" networks='["a.record"]'}`
const DIRECTIVE2 = `::chart{source="statistics" networks='["b.record"]'}`

function focusReportTab(reportId: string, groupId = GROUP_ID) {
  const entry = { key: `report:${reportId}`, desc: { kind: "report" as const, reportId, projectId: PROJECT }, state: { fields: {}, scratch: {} } }
  useTabStore.setState({
    activeProjectId: PROJECT,
    projects: {
      [PROJECT]: { groups: [{ id: groupId, entries: [entry], activeKey: entry.key }], focusedGroupId: groupId },
    },
  })
}

/** Both split groups holding the same report (same tab key in each, entry
 *  identity is (groupId, key)), `focusedGroupId` naming which one is on screen. */
function focusReportInBothGroups(reportId: string, focusedGroupId: string) {
  const entry = () => ({ key: `report:${reportId}`, desc: { kind: "report" as const, reportId, projectId: PROJECT }, state: { fields: {}, scratch: {} } })
  useTabStore.setState({
    activeProjectId: PROJECT,
    projects: {
      [PROJECT]: {
        groups: [
          { id: "g1", entries: [entry()], activeKey: `report:${reportId}` },
          { id: "g2", entries: [entry()], activeKey: `report:${reportId}` },
        ],
        focusedGroupId,
      },
    },
  })
}

/** Fires the editor's own `focus` event directly, the same signal
 *  `registerReportEditor` listens for. A real DOM focus needs a mounted view
 *  and a `requestAnimationFrame`, neither of which this file needs. */
function emitFocus(editor: Editor) {
  editor.emit("focus", { editor, event: new FocusEvent("focus"), transaction: editor.state.tr })
}

afterEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
  vi.clearAllMocks()
})

describe("useInsertTarget", () => {
  it("is null with no focused report tab", () => {
    const editor = newReportEditor({ content: "Body.", editable: true })
    registerReportEditor(REPORT_ID, GROUP_ID, editor)

    const { result } = renderHook(() => useInsertTarget())
    expect(result.current).toBeNull()
    editor.destroy()
  })

  it("is null for a focused report whose editor is read-only", () => {
    const editor = newReportEditor({ content: "Body.", editable: false })
    registerReportEditor(REPORT_ID, GROUP_ID, editor)
    focusReportTab(REPORT_ID)

    const { result } = renderHook(() => useInsertTarget())
    expect(result.current).toBeNull()
    editor.destroy()
  })

  it("appends a block at the end for an editor that was never focused", () => {
    const editor = newReportEditor({ content: "Intro.", editable: true })
    registerReportEditor(REPORT_ID, GROUP_ID, editor)
    focusReportTab(REPORT_ID)

    const { result } = renderHook(() => useInsertTarget())
    expect(result.current).not.toBeNull()
    act(() => result.current!.insert(DIRECTIVE))

    const markdown = editorMarkdown(editor)
    expect(markdown.startsWith("Intro.")).toBe(true)
    expect(markdown.endsWith(DIRECTIVE)).toBe(true)
    editor.destroy()
  })

  it("inserts at the current selection once focused", () => {
    const editor = newReportEditor({ content: "Before.\n\nAfter.", editable: true })
    registerReportEditor(REPORT_ID, GROUP_ID, editor)
    focusReportTab(REPORT_ID)
    emitFocus(editor)
    editor.commands.setTextSelection(0)

    const { result } = renderHook(() => useInsertTarget())
    act(() => result.current!.insert(DIRECTIVE))

    const markdown = editorMarkdown(editor)
    expect(markdown.startsWith(DIRECTIVE)).toBe(true)
    expect(markdown.endsWith("After.")).toBe(true)
    editor.destroy()
  })

  it("keeps a selected text range and inserts the directive after it, instead of replacing it", () => {
    const editor = newReportEditor({ content: "Before selected text after.", editable: true })
    registerReportEditor(REPORT_ID, GROUP_ID, editor)
    focusReportTab(REPORT_ID)
    emitFocus(editor)
    // Selects the word "selected" (a text range, not a collapsed cursor).
    editor.commands.setTextSelection({ from: 8, to: 16 })

    const { result } = renderHook(() => useInsertTarget())
    act(() => result.current!.insert(DIRECTIVE))

    // A block-level directive splits the paragraph around the insertion point, but
    // the selected text itself ("selected") must survive, not be replaced by the directive.
    const markdown = editorMarkdown(editor)
    expect(markdown).toContain("selected")
    expect(markdown).toContain("text after.")
    expect(markdown).toContain(DIRECTIVE)
    editor.destroy()
  })

  it("keeps a selected plot node and inserts the new one after it, instead of replacing it", () => {
    const editor = newReportEditor({ content: DIRECTIVE, editable: true })
    registerReportEditor(REPORT_ID, GROUP_ID, editor)
    focusReportTab(REPORT_ID)
    emitFocus(editor)
    editor.commands.setNodeSelection(0)
    expect(editor.state.selection.constructor.name).toBe("NodeSelection")

    const { result } = renderHook(() => useInsertTarget())
    act(() => result.current!.insert(DIRECTIVE2))

    const markdown = editorMarkdown(editor)
    expect(markdown).toContain(DIRECTIVE)
    expect(markdown).toContain(DIRECTIVE2)
    expect(markdown.indexOf(DIRECTIVE)).toBeLessThan(markdown.indexOf(DIRECTIVE2))
    editor.destroy()
  })

  it("round-trips the inserted directive to the same markdown and confirms with a toast", () => {
    const editor = newReportEditor({ content: "", editable: true })
    registerReportEditor(REPORT_ID, GROUP_ID, editor)
    focusReportTab(REPORT_ID)

    const { result } = renderHook(() => useInsertTarget())
    act(() => result.current!.insert(DIRECTIVE))

    expect(editorMarkdown(editor)).toBe(DIRECTIVE)
    expect(toast.success).toHaveBeenCalledWith("Added to report")
    editor.destroy()
  })

  it("is null again once the editor is unregistered", () => {
    const editor = newReportEditor({ content: "Body.", editable: true })
    const unregister = registerReportEditor(REPORT_ID, GROUP_ID, editor)
    focusReportTab(REPORT_ID)

    const { result, rerender } = renderHook(() => useInsertTarget())
    expect(result.current).not.toBeNull()

    act(() => unregister())
    rerender()
    expect(result.current).toBeNull()
    editor.destroy()
  })

  it("reacts to the editor's editability flipping, without remounting", () => {
    const editor = newReportEditor({ content: "Body.", editable: true })
    registerReportEditor(REPORT_ID, GROUP_ID, editor)
    focusReportTab(REPORT_ID)

    const { result, rerender } = renderHook(() => useInsertTarget())
    expect(result.current).not.toBeNull()

    // Mirrors `use-report-doc.ts`'s own call: `setEditable(..., false)` emits
    // no editor event, so the registry has to be told explicitly.
    act(() => {
      editor.setEditable(false, false)
      touchReportEditors()
    })
    rerender()
    expect(result.current).toBeNull()

    act(() => {
      editor.setEditable(true, false)
      touchReportEditors()
    })
    rerender()
    expect(result.current).not.toBeNull()
    editor.destroy()
  })

  it("targets the focused group's editor when the same report is open in both split groups", () => {
    const editorLeft = newReportEditor({ content: "Left.", editable: true })
    const editorRight = newReportEditor({ content: "Right.", editable: true })
    const unregisterLeft = registerReportEditor(REPORT_ID, "g1", editorLeft)
    const unregisterRight = registerReportEditor(REPORT_ID, "g2", editorRight)

    focusReportInBothGroups(REPORT_ID, "g1")
    const { result, rerender } = renderHook(() => useInsertTarget())
    act(() => result.current!.insert(DIRECTIVE))
    expect(editorMarkdown(editorLeft)).toContain(DIRECTIVE)
    expect(editorMarkdown(editorRight)).toBe("Right.")

    focusReportInBothGroups(REPORT_ID, "g2")
    rerender()
    act(() => result.current!.insert(DIRECTIVE))
    expect(editorMarkdown(editorRight)).toContain(DIRECTIVE)

    // Closing the left tab (group g1) leaves the still-open right one targetable.
    unregisterLeft()
    rerender()
    expect(result.current).not.toBeNull()

    unregisterRight()
    editorLeft.destroy()
    editorRight.destroy()
  })
})
