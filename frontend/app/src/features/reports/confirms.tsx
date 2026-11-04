import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteReport, useReport } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"
import { clearStash } from "./drafts"

type DeleteRequest = Extract<DialogRequest, { kind: "deleteReport" }>
type DiscardRequest = Extract<DialogRequest, { kind: "discardTab" }>

export function DeleteReportConfirm({
  request,
  onOpenChange,
  onDeleted,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
  /** Called once the delete resolves, before the dialog closes. */
  onDeleted?: () => void
}) {
  const remove = useDeleteReport()
  return (
    <ConfirmDialog
      title="Delete report?"
      description={`“${request.label}” and everything written in it will be permanently deleted.`}
      confirmLabel="Delete report"
      cancelLabel="Keep report"
      onConfirm={() =>
        remove
          .mutateAsync(request.id)
          .then(() => {
            clearStash(request.id)
            onDeleted?.()
            onOpenChange(false)
          })
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}

/**
 * The stop between a close and edits that live only in memory. The workspace
 * raises it only when a tab it would close is dirty.
 */
export function DiscardEditsConfirm({
  request,
  onOpenChange,
}: {
  request: DiscardRequest
  onOpenChange: (open: boolean) => void
}) {
  const reportIds = request.tabs.flatMap(({ desc }) => (desc.kind === "report" ? [desc.reportId] : []))
  const single = request.mode === "close" ? reportIds[0] : undefined
  // The warm cache, not a fetch: the tab being closed was just rendered from it.
  const { data: report } = useReport(single)
  const name = report?.name?.trim()

  const description =
    request.mode === "close"
      ? `${name ? `“${name}”` : "This report"} has edits that could not be saved. Closing the tab discards them.`
      : "Some tabs in this group have edits that could not be saved. Closing them discards those edits."

  const confirm = () => {
    for (const id of reportIds) clearStash(id)
    request.discard()
    onOpenChange(false)
  }

  return (
    <ConfirmDialog
      title={request.mode === "close" ? "Discard unsaved edits?" : "Discard unsaved edits in other tabs?"}
      description={description}
      confirmLabel="Discard changes"
      cancelLabel="Keep editing"
      onConfirm={confirm}
      onOpenChange={onOpenChange}
    />
  )
}
