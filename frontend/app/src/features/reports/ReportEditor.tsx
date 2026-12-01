/**
 * The report page, a 900px reading column with the title, the Tiptap body and a toolbar.
 */
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react"
import type { Editor } from "@tiptap/core"
import { EditorContent } from "@tiptap/react"
import { DragHandle } from "@tiptap/extension-drag-handle-react"
import { Check, CloudOff, GripVertical, Loader2, MoreHorizontal, Trash2 } from "lucide-react"
import { DetailSkeleton } from "@/components/skeletons"
import { IconButton } from "@/components/icon-button"
import { Toolbar } from "@/workspace"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { ProjectResponse, ReportResponse } from "@/lib/api/types"
import { useProject } from "@/lib/api/queries"
import { formatRelative } from "@/lib/format"
import { canEdit } from "@/lib/roles"
import { showDialog } from "@/stores/dialogs"
import { Toc } from "./Toc"
import { useReportDoc, type ReportDoc, type SaveState } from "./use-report-doc"

/** The per-block hover handle, drag to reorder, or open its menu for the one
 * action it carries today, Delete. `onNodeChange` is the plugin's own way of
 * telling us which node the handle is currently sitting over, the delete
 * action reads that ref rather than the editor's selection, since hovering
 * a block never selects it. */
function ReportDragHandle({ editor }: { editor: Editor }) {
  const target = useRef<{ pos: number; size: number } | null>(null)

  return (
    <DragHandle
      editor={editor}
      className="report-drag-handle"
      onNodeChange={({ node, pos }) => {
        target.current = node ? { pos, size: node.nodeSize } : null
      }}
    >
      <DropdownMenu>
        <DropdownMenuTrigger render={<IconButton label="Drag or open block menu" size="icon-sm" />}>
          <GripVertical className="size-4" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          <DropdownMenuItem
            variant="destructive"
            onClick={() => {
              const block = target.current
              if (!block) return
              editor
                .chain()
                .focus()
                .deleteRange({ from: block.pos, to: block.pos + block.size })
                .run()
            }}
          >
            <Trash2 className="size-4" />
            Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </DragHandle>
  )
}

/**
 * The report pane's own body, a toolbar (save state, the more menu) and the
 * scrolling document.
 */
function ReportEditorBody({
  report,
  editor,
  project,
  titleDraft,
  titleRef,
  onTitleChange,
  editable,
  saveState,
  saveError,
  retry,
  draft,
}: {
  report: ReportResponse
  editor: Editor
  project: ProjectResponse | undefined
  titleDraft: string
  titleRef: RefObject<HTMLTextAreaElement | null>
  onTitleChange: (value: string) => void
  editable: boolean
  saveState: SaveState
  saveError: string | null
  retry: () => void
  draft: ReportDoc["draft"]
}) {
  return (
    <div className="relative flex h-full flex-col print:h-auto">
      <Toolbar
        end={
          <>
            {/* An autosaving editor needs a positive saved beat, or the user
                hunts for a save button, and a failure has to look like one.
                Saving comes first, so a retry in flight reads as progress rather
                than as the failure it is trying to clear. */}
            {saveState === "saving" ? (
              <span className="flex items-center gap-1 text-xs text-muted-foreground">
                <Loader2 className="size-3 animate-spin" />
                Saving…
              </span>
            ) : saveState === "error" ? (
              <span className="flex items-center gap-1 text-xs text-destructive">
                <CloudOff className="size-3" />
                <span title={saveError ?? undefined}>Not saved</span>
                <Button variant="ghost" size="xs" className="h-auto px-1 py-0" onClick={retry}>
                  Retry
                </Button>
              </span>
            ) : (
              <span className="flex items-center gap-1 text-xs text-muted-foreground">
                <Check className="size-3" />
                Saved
              </span>
            )}

            <DropdownMenu>
              <DropdownMenuTrigger render={<IconButton label="More actions" />}>
                <MoreHorizontal className="size-4" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem
                  variant="destructive"
                  disabled={!editable}
                  onClick={() =>
                    showDialog({ kind: "delete-report", id: report.id, label: report.name })
                  }
                >
                  <Trash2 className="size-4" />
                  Delete report
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        }
      />

      {draft && (
        <div
          role="status"
          className="flex items-center gap-2 border-b bg-muted px-4 py-2 text-sm text-foreground print:hidden"
        >
          <span className="flex-1">Edits from an earlier session were not saved.</span>
          <Button variant="outline" size="xs" disabled={!editable} onClick={draft.restore}>
            Restore
          </Button>
          <Button variant="ghost" size="xs" onClick={draft.discard}>
            Discard
          </Button>
        </div>
      )}

      <div className="@container min-h-0 flex-1 overflow-y-auto">
        <div className="report-doc mx-auto px-8 py-10 print:max-w-none print:p-0">
          <textarea
            ref={titleRef}
            rows={1}
            className="report-title w-full resize-none overflow-hidden border-none bg-transparent leading-tight font-semibold text-foreground outline-none placeholder:text-muted-foreground/50"
            value={titleDraft}
            placeholder="Untitled report"
            readOnly={!editable}
            aria-label="Report title"
            onChange={(e) => onTitleChange(e.target.value)}
            onKeyDown={(e) => {
              // A title is one logical line that wraps visually, not a
              // multi-line field, Enter moves focus into the body instead
              // of inserting a newline. Not while composing, the Enter
              // that commits an IME candidate (e.g. Japanese, Chinese
              // input) must not also yank focus out of the field.
              if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                e.preventDefault()
                editor.chain().focus("start").run()
              }
            }}
          />
          <div className="mt-1 mb-8 text-xs text-muted-foreground">
            {project ? project.name : "…"} · Updated {formatRelative(report.updated_at)}
          </div>
          <EditorContent editor={editor} />
          {editable && <ReportDragHandle editor={editor} />}
        </div>
      </div>
      <Toc editor={editor} />
    </div>
  )
}

export default function ReportEditor({ reportId }: { reportId: string }) {
  const { report, editor, saveState, saveError, retry, rename, draft } = useReportDoc(reportId)
  const { data: project } = useProject(report?.project_id)

  // The input's own text, decoupled from the committed name, a blank field
  // reads as still typing, not as a rename to nothing, so clearing the
  // title to type a fresh one never blanks the committed name (and with it
  // the tab label) mid-edit. Resyncs whenever the committed name itself
  // changes, the initial load, a conflict's adoption, or this input's own
  // committed edit landing back unchanged.
  const reportName = report?.name
  const [titleDraft, setTitleDraft] = useState(reportName ?? "")
  useEffect(() => {
    if (reportName !== undefined) setTitleDraft(reportName)
  }, [reportName])

  // An auto-growing textarea rather than a single-line input, a long,
  // unbroken title clips mid-glyph in a fixed-height field at narrow
  // viewports, so the title has to wrap. Height tracks content on every
  // keystroke and on the initial/committed value landing (`titleDraft`
  // covers both), reset to `auto` first so a shrink (deleting a wrapped
  // line) is measured too, not just growth.
  const titleRef = useRef<HTMLTextAreaElement>(null)
  useLayoutEffect(() => {
    const el = titleRef.current
    if (!el) return
    el.style.height = "auto"
    el.style.height = `${el.scrollHeight}px`
  }, [titleDraft])

  if (!report || !editor) return <DetailSkeleton />

  const editable = canEdit(report.effective_role)

  const onTitleChange = (value: string) => {
    setTitleDraft(value)
    // An empty or whitespace-only title never commits, the report keeps its
    // last real name (and the tab its last real label) until the user types
    // one. The input itself still shows the blank field and its placeholder.
    if (value.trim()) rename(value)
  }

  return (
    <ReportEditorBody
      report={report}
      editor={editor}
      project={project}
      titleDraft={titleDraft}
      titleRef={titleRef}
      onTitleChange={onTitleChange}
      editable={editable}
      saveState={saveState}
      saveError={saveError}
      retry={retry}
      draft={draft}
    />
  )
}
