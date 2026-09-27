/**
 * The report page, a 900px reading column holding the title and the Tiptap
 * body, with the identity bar carrying the delete action and the autosave
 * beat. One always-editable page, no read/live/source modes, no CodeMirror
 * source view. `ReportTab` supplies the id and what to render when the
 * report is gone, everything else is this component's own.
 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react"
import type { Editor } from "@tiptap/core"
import { EditorContent } from "@tiptap/react"
import { DragHandle } from "@tiptap/extension-drag-handle-react"
import {
  ArrowRightLeft,
  Check,
  CloudOff,
  Eraser,
  GripVertical,
  Loader2,
  MoreHorizontal,
  Play,
  Trash2,
} from "lucide-react"
import { DetailSkeleton } from "@/components/skeletons"
import { IconButton } from "@/components/icon-button"
import { IdentityBar } from "@/components/shell/IdentityBar"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { ProjectResponse, ReportResponse } from "@/lib/api/client"
import { useClearReportOutputs, useProject } from "@/lib/api/queries"
import { formatRelative } from "@/lib/format"
import { canEdit } from "@/lib/roles"
import { showDialog } from "@/stores/dialogs"
import { useCellRun } from "./cell-bindings"
import { CellRunProvider } from "./cell-run"
import { ExecGate } from "./ExecGate"
import { ReportProjectContext } from "./report-context"
import { plotNetworks, swapPlotNetwork } from "./swap-network"
import { Toc } from "./Toc"
import { useReportDoc, type SaveState } from "./use-report-doc"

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
              editor.chain().focus().deleteRange({ from: block.pos, to: block.pos + block.size }).run()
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

/** The chrome (border, background, ring, shadow) `MapPalette`'s own
 *  bottom-centre pill uses, positioned the same way against this component's
 *  `relative` root; only the padding/gap differ, sized for text and a Stop
 *  button rather than a row of icon buttons. */
const RUN_PILL_CLASSES =
  "absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-2 rounded-full border border-border bg-popover px-3 py-1.5 text-xs text-popover-foreground shadow-sm ring-1 ring-foreground/10"

/**
 * The report pane's own body: identity bar (title, run/save controls, the
 * more menu), the scrolling document and the floating run pill. Split out of
 * `ReportEditor` so it renders *inside* `CellRunProvider`, since a context
 * provider's own element can't be read from the component that creates it,
 * only from a descendant, so `useCellRun()` has to live down here.
 */
function ReportEditorBody({
  report,
  editor,
  project,
  titleDraft,
  titleRef,
  onTitleChange,
  editable,
  referencedNetworks,
  saveState,
  saveError,
  retry,
}: {
  report: ReportResponse
  editor: Editor
  project: ProjectResponse | undefined
  titleDraft: string
  titleRef: RefObject<HTMLTextAreaElement | null>
  onTitleChange: (value: string) => void
  editable: boolean
  referencedNetworks: string[]
  saveState: SaveState
  saveError: string | null
  retry: () => void
}) {
  const { bindings, run, isRunning, isStarting, isStopping, start, stop } = useCellRun()
  const clearOutputs = useClearReportOutputs()

  return (
    <div className="relative flex h-full flex-col print:h-auto">
      <IdentityBar
        className="print:hidden"
        actions={
          <>
            {editable && bindings.length > 0 && (
              <ExecGate>
                {(off) => (
                  <Button variant="ghost" size="sm" disabled={off || isRunning || isStarting} onClick={() => start()}>
                    <Play className="size-4" />
                    Run all
                  </Button>
                )}
              </ExecGate>
            )}
            <DropdownMenu>
              <DropdownMenuTrigger render={<IconButton label="More actions" />}>
                <MoreHorizontal className="size-4" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem
                  disabled={!editable || referencedNetworks.length === 0}
                  onClick={() =>
                    showDialog({
                      kind: "swapNetwork",
                      projectId: report.project_id,
                      plotNetworks: referencedNetworks,
                      // The dialog can outlive the editor it targets (a save's
                      // conflict adoption, the tab closing while it's open), so
                      // this guards against dispatching a transaction into a
                      // destroyed ProseMirror view.
                      swap: (from, to) => (editor.isDestroyed ? 0 : swapPlotNetwork(editor, from, to)),
                    })
                  }
                >
                  <ArrowRightLeft className="size-4" />
                  Swap network...
                </DropdownMenuItem>
                <DropdownMenuItem disabled={!editable} onClick={() => clearOutputs.mutate(report.id)}>
                  <Eraser className="size-4" />
                  Clear outputs
                </DropdownMenuItem>
                <DropdownMenuItem
                  variant="destructive"
                  disabled={!editable}
                  onClick={() => showDialog({ kind: "deleteReport", id: report.id, label: report.name })}
                >
                  <Trash2 className="size-4" />
                  Delete report
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>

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
          </>
        }
      >
        <span className="min-w-0 truncate px-1 text-sm font-medium">{report.name || "Untitled report"}</span>
      </IdentityBar>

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
      {editable && isRunning && run && (
        <div className={RUN_PILL_CLASSES}>
          <Loader2 className="size-3.5 animate-spin" />
          <span>
            {run.current == null
              ? "Starting…"
              : `Running cell ${Math.min(run.current + 1, run.total)} of ${run.total}`}
          </span>
          <Button variant="ghost" size="xs" disabled={isStopping} onClick={stop}>
            Stop
          </Button>
        </div>
      )}
      <Toc editor={editor} />
    </div>
  )
}

export default function ReportEditor({
  reportId,
  groupId,
  unavailable,
}: {
  reportId: string
  /** The editor group holding this tab, so the same report open in both
   *  split groups registers two distinct editors with chat's registry. */
  groupId: string
  /** What to render when the report is gone, close the tab, or link back to the list. */
  unavailable: (error: unknown, retry: () => void) => ReactNode
}) {
  const { report, editor, saveState, saveError, retry, rename, flush, isLoading, error, refetch } =
    useReportDoc(reportId, groupId)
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

  // A surface pointing at a report that is gone (deleted elsewhere, stale deep
  // link). Without this the document sits on its spinner forever.
  if (error || (!isLoading && !report)) {
    return <>{unavailable(error ?? "It may have been deleted.", () => void refetch())}</>
  }
  if (!report || !editor) return <DetailSkeleton />

  const editable = canEdit(report.effective_role)
  // Read fresh at render time rather than memoized: the body's working truth
  // is the editor itself (see use-report-doc.ts's module doc comment), not
  // React state, so this is only ever as fresh as the next re-render, good
  // enough for a menu item's disabled state, which isn't on the hot edit path.
  const referencedNetworks = plotNetworks(editor)

  const onTitleChange = (value: string) => {
    setTitleDraft(value)
    // An empty or whitespace-only title never commits, the report keeps its
    // last real name (and the tab its last real label) until the user types
    // one. The input itself still shows the blank field and its placeholder.
    if (value.trim()) rename(value)
  }

  return (
    <ReportProjectContext.Provider value={report.project_id}>
      <CellRunProvider reportId={report.id} editor={editor} flush={flush}>
        <ReportEditorBody
          report={report}
          editor={editor}
          project={project}
          titleDraft={titleDraft}
          titleRef={titleRef}
          onTitleChange={onTitleChange}
          editable={editable}
          referencedNetworks={referencedNetworks}
          saveState={saveState}
          saveError={saveError}
          retry={retry}
        />
      </CellRunProvider>
    </ReportProjectContext.Provider>
  )
}
