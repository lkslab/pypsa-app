/**
 * The report page: a 900px reading column holding the title and the Tiptap
 * body, with the identity bar carrying the delete action and the autosave
 * beat. One always-editable page — no read/live/source modes, no CodeMirror
 * source view. `ReportTab` supplies the id and what to render when the
 * report is gone; everything else is this component's own.
 */
import type { ReactNode } from "react"
import { EditorContent } from "@tiptap/react"
import { Check, CloudOff, Loader2, MoreHorizontal, Trash2 } from "lucide-react"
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
import { useProject } from "@/lib/api/queries"
import { formatRelative } from "@/lib/format"
import { canEdit } from "@/lib/roles"
import { showDialog } from "@/stores/dialogs"
import { useReportDoc } from "./use-report-doc"

export default function ReportEditor({
  reportId,
  unavailable,
}: {
  reportId: string
  /** What to render when the report is gone — close the tab, or link back to the list. */
  unavailable: (error: unknown, retry: () => void) => ReactNode
}) {
  const { report, editor, saveState, saveError, retry, rename, isLoading, error, refetch } =
    useReportDoc(reportId)
  const { data: project } = useProject(report?.project_id)

  // A surface pointing at a report that is gone (deleted elsewhere, stale deep
  // link). Without this the document sits on its spinner forever.
  if (error || (!isLoading && !report)) {
    return <>{unavailable(error ?? "It may have been deleted.", () => void refetch())}</>
  }
  if (!report || !editor) return <DetailSkeleton />

  const editable = canEdit(report.effective_role)

  return (
    <div className="flex h-full flex-col print:h-auto">
      <IdentityBar
        className="print:hidden"
        actions={
          <>
            <DropdownMenu>
              <DropdownMenuTrigger render={<IconButton label="More actions" />}>
                <MoreHorizontal className="size-4" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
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

            {/* An autosaving editor needs a positive "saved" beat, or the user
                hunts for a save button; and a failure has to look like one.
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

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="report-doc mx-auto px-8 py-10 print:max-w-none print:p-0">
          <input
            className="report-title w-full border-none bg-transparent leading-tight font-semibold text-foreground outline-none placeholder:text-muted-foreground/50"
            value={report.name}
            placeholder="Untitled report"
            readOnly={!editable}
            aria-label="Report title"
            onChange={(e) => rename(e.target.value)}
          />
          <div className="mt-1 mb-8 text-xs text-muted-foreground">
            {project ? project.name : "…"} · Updated {formatRelative(report.updated_at)}
          </div>
          <EditorContent editor={editor} />
        </div>
      </div>
    </div>
  )
}
