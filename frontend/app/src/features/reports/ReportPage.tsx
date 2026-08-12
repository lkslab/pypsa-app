/**
 * A report, in a tab of its own.
 *
 * A report is its own artifact rather than a view on a network: it can be about
 * several networks at once, or about none yet. Which networks it is about is the
 * report's own state, saved with it, so the same document reads the same wherever
 * it is opened.
 */
import { lazy, Suspense, useRef, useState } from "react"
import { Check, CloudOff, Loader2, MoreHorizontal, Pencil, Plus, Printer, Trash2, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { UnavailableTab } from "@/components/UnavailableTab"
import { useNetwork, useReport } from "@/lib/api/queries"
import { useMayWrite } from "@/stores/auth"
import { showDialog } from "@/stores/dialogs"
import { useTabEntry } from "@/stores/tab-context"
import { AttachNetworksDialog } from "./AttachNetworksDialog"
import { BlockDialog } from "./BlockDialog"
import { ReportDocument } from "./ReportDocument"
import { TocList } from "./Toc"
import type { ReportEditorHandle } from "./ReportEditor"
import type { ChartBlock, KpiBlock } from "./blocks"
import { useReportDraft } from "./use-report"

// CodeMirror is only needed once someone edits, so it stays out of the main chunk.
const ReportEditor = lazy(() => import("./ReportEditor").then((m) => ({ default: m.ReportEditor })))
type Mode = "read" | "live" | "source"

export default function ReportPage() {
  const { entry } = useTabEntry()
  const reportId = entry.desc.kind === "report" ? entry.desc.reportId : undefined
  const { data: fetched, isLoading, error } = useReport(reportId)
  const mayWrite = useMayWrite()
  // The block the dialog is configuring, reached from a widget's toolbar. The
  // editor holds the text, so a save goes back through the fence it came from.
  const [editing, setEditing] = useState<ChartBlock | KpiBlock | null>(null)
  const [renaming, setRenaming] = useState(false)
  const [attaching, setAttaching] = useState(false)
  // Authoring is the default for whoever owns the report, and reading is a choice.
  const [mode, setMode] = useState<Mode>("live")
  const editorRef = useRef<ReportEditorHandle>(null)

  const draft = useReportDraft(fetched ?? null)
  const report = draft.report

  if (!reportId) return null

  // A tab pointing at a report that is gone (deleted elsewhere, stale deep link).
  // Without this the document sits on its spinner forever.
  if (error || (!isLoading && !report)) {
    return (
      <UnavailableTab
        title="This report is unavailable"
        message={error instanceof Error ? error.message : "It may have been deleted."}
        desc={{ kind: "report", reportId }}
      />
    )
  }
  if (!report) return <Spinner />

  // Reports are authored, not shared: only the owner edits.
  const editable = mayWrite(report.owner.username)
  // Nobody who cannot write gets an editor, so there is nothing to toggle either.
  const effectiveMode: Mode = editable ? mode : "read"
  const networkIds = report.network_ids

  /** The text is the truth, so the dialog rewrites the fence rather than the content. */
  const submitBlock = (next: ChartBlock | KpiBlock) => {
    editorRef.current?.replaceBlock(next)
    setEditing(null)
  }

  /**
   * Paper gets the reading view, whichever mode the author was in. Two frames,
   * because the first only guarantees React has committed and the reading column
   * still has to lay out before the print dialog freezes the page.
   */
  const printReport = () => {
    if (effectiveMode === "read") {
      window.print()
      return
    }
    setMode("read")
    requestAnimationFrame(() => requestAnimationFrame(() => window.print()))
  }

  const toggleNetwork = (id: string) =>
    draft.setNetworks(
      networkIds.includes(id) ? networkIds.filter((n) => n !== id) : [...networkIds, id],
    )

  return (
    <div className="flex h-full flex-col print:h-auto">
      <div className="flex shrink-0 items-center gap-2 border-b border-border bg-background px-3 py-1.5 print:hidden">
        <span className="px-1 text-sm font-medium">{report.name}</span>

        <DropdownMenu>
          <DropdownMenuTrigger
            render={<Button variant="ghost" size="icon-xs" aria-label="Report actions" />}
          >
            <MoreHorizontal />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem onClick={() => setRenaming(true)} disabled={!editable}>
              <Pencil />
              Rename
            </DropdownMenuItem>
            <DropdownMenuItem
              variant="destructive"
              disabled={!editable}
              onClick={() => showDialog({ kind: "deleteReport", id: report.id, label: report.name })}
            >
              <Trash2 />
              Delete report
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>

        <div className="flex min-w-0 items-center gap-1 overflow-x-auto">
          {networkIds.map((id) => (
            <NetworkChip
              key={id}
              networkId={id}
              onDetach={editable ? () => toggleNetwork(id) : undefined}
            />
          ))}
          {editable && (
            <Button variant="ghost" size="xs" onClick={() => setAttaching(true)}>
              <Plus />
              {networkIds.length ? "Network" : "Attach networks"}
            </Button>
          )}
        </div>

        <div className="ml-auto flex items-center gap-2">
          {/* An autosaving editor needs a positive "saved" beat, or the user
              hunts for a save button; and a failure has to look like one.
              Saving comes first, so a retry in flight reads as progress rather
              than as the failure it is trying to clear. */}
          {draft.saving ? (
            <span className="flex items-center gap-1 text-xs text-muted-foreground">
              <Loader2 className="size-3 animate-spin" />
              Saving…
            </span>
          ) : draft.unsaved ? (
            <span className="flex items-center gap-1 text-xs text-destructive">
              <CloudOff className="size-3" />
              {/* The reason belongs on the chip: "Not saved" alone leaves the
                  user guessing whether it is their doing. */}
              <span title={draft.saveError ?? undefined}>Not saved</span>
              {draft.saveError && (
                <Button variant="ghost" size="xs" className="h-auto px-1 py-0" onClick={draft.retry}>
                  Retry
                </Button>
              )}
            </span>
          ) : (
            <span className="flex items-center gap-1 text-xs text-muted-foreground">
              <Check className="size-3" />
              Saved
            </span>
          )}
          {editable && (
            <ToggleGroup
              variant="outline"
              spacing={0}
              size="sm"
              value={[effectiveMode]}
              onValueChange={(v) => v[0] && setMode(v[0] as Mode)}
              className="print:hidden"
            >
              <ToggleGroupItem value="read" aria-label="Reading view">
                Read
              </ToggleGroupItem>
              <ToggleGroupItem value="live" aria-label="Live preview">
                Live
              </ToggleGroupItem>
              <ToggleGroupItem value="source" aria-label="Source mode">
                Source
              </ToggleGroupItem>
            </ToggleGroup>
          )}
          <Button variant="ghost" size="sm" onClick={printReport}>
            <Printer />
            Print
          </Button>
        </div>
      </div>

      <div className="min-h-0 flex-1">
        {effectiveMode === "read" ? (
          <ReportDocument networkIds={networkIds} reportName={report.name} content={report.content} />
        ) : (
          <Suspense fallback={<Spinner />}>
            {/* Same geometry as the reading column, so the rail sits beside the text
                in every mode rather than at the window's edge. */}
            <div className="@container mx-auto flex h-full min-h-0 w-full max-w-[1320px] gap-10 px-8">
              <div className="h-full min-w-0 max-w-[1100px] flex-1">
                <ReportEditor
                  ref={editorRef}
                  networkIds={networkIds}
                  content={report.content}
                  update={draft.update}
                  mode={effectiveMode}
                  onEditBlock={setEditing}
                />
              </div>
              <TocList
                sections={report.content.sections ?? []}
                onJump={(index) => editorRef.current?.jumpToSection(index)}
              />
            </div>
          </Suspense>
        )}
      </div>

      <BlockDialog
        open={!!editing}
        onOpenChange={(open) => !open && setEditing(null)}
        block={editing}
        onSubmit={submitBlock}
      />

      <AttachNetworksDialog
        open={attaching}
        onOpenChange={setAttaching}
        attached={networkIds}
        onToggle={toggleNetwork}
      />

      {/* Keyed so each opening starts from the current name, with no effect to sync it. */}
      <RenameDialog
        key={`${renaming}:${report.name}`}
        open={renaming}
        initial={report.name}
        onOpenChange={setRenaming}
        onSubmit={draft.rename}
      />
    </div>
  )
}

/** One attached network, named. Detaching is the owner's, so the X is conditional. */
function NetworkChip({ networkId, onDetach }: { networkId: string; onDetach?: () => void }) {
  const { data: network } = useNetwork(networkId)
  return (
    <span className="flex h-6 shrink-0 items-center gap-1 rounded-md bg-surface-low pl-2 pr-1 text-xs">
      <span className="max-w-40 truncate">{network ? network.name || network.filename : "…"}</span>
      {onDetach && (
        <button
          aria-label="Detach network"
          onClick={onDetach}
          className="rounded-sm p-0.5 opacity-60 hover:opacity-100"
        >
          <X className="size-3" />
        </button>
      )}
    </span>
  )
}

function RenameDialog({
  open,
  initial,
  onOpenChange,
  onSubmit,
}: {
  open: boolean
  initial: string
  onOpenChange: (open: boolean) => void
  onSubmit: (name: string) => void
}) {
  const [name, setName] = useState(initial)

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-sm">
        <DialogHeader>
          <DialogTitle>Rename report</DialogTitle>
        </DialogHeader>
        <form
          onSubmit={(e) => {
            e.preventDefault()
            const value = name.trim()
            if (!value) return
            onSubmit(value)
            onOpenChange(false)
          }}
        >
          <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="Report name" />
          <DialogFooter className="mt-4">
            <Button type="submit" disabled={!name.trim()}>
              Rename
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
