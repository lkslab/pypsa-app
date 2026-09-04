import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteReport, useReport } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"
import { clearDirty, isDirtyKey } from "@/stores/dirty"
import { clearStash } from "@/stores/report-drafts"
import { groupsOf, useTabStore } from "@/stores/tabs"

type DeleteRequest = Extract<DialogRequest, { kind: "deleteReport" }>
type DiscardRequest = Extract<DialogRequest, { kind: "discardTab" }>

export function DeleteReportConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteReport()
  return (
    <ConfirmDialog
      title="Delete report?"
      // Charts and prose are authored here, so say what is lost. The attached
      // networks are only referenced and survive.
      description={`“${request.label}” and everything written in it will be permanently deleted. The networks it reads stay.`}
      confirmLabel="Delete report"
      cancelLabel="Keep report"
      onConfirm={() =>
        remove
          .mutateAsync(request.id)
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}

/** The dirty tabs a close would take with it, resolved from the store at render time. */
function affectedKeys(request: DiscardRequest): { key: string; reportId?: string }[] {
  const group = groupsOf(useTabStore.getState()).find((g) => g.id === request.groupId)
  const entries = (group?.entries ?? []).filter((e) =>
    request.mode === "close" ? e.key === request.key : e.key !== request.key,
  )
  return entries
    .filter((e) => isDirtyKey(e.key))
    .map((e) => ({ key: e.key, reportId: e.desc.kind === "report" ? e.desc.reportId : undefined }))
}

/**
 * The stop between a close and edits that live only in memory. Reached only when
 * something is actually dirty — see stores/close-guard.ts.
 */
export function DiscardEditsConfirm({
  request,
  onOpenChange,
}: {
  request: DiscardRequest
  onOpenChange: (open: boolean) => void
}) {
  const affected = affectedKeys(request)
  const single = request.mode === "close" ? affected[0] : undefined
  // The warm cache, not a fetch: the tab being closed was just rendered from it.
  const { data: report } = useReport(single?.reportId)
  const name = report?.name?.trim()

  const description =
    request.mode === "close"
      ? `${name ? `“${name}”` : "This report"} has edits that could not be saved. Closing the tab discards them.`
      : "Some tabs in this group have edits that could not be saved. Closing them discards those edits."

  const confirm = () => {
    for (const { key, reportId } of affected) {
      if (reportId) clearStash(reportId)
      clearDirty(key)
    }
    const tabs = useTabStore.getState()
    if (request.mode === "close") tabs.close(request.groupId, request.key)
    else tabs.closeOthers(request.groupId, request.key)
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
