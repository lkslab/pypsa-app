import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useCancelRun, useDeleteRun } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type CancelRequest = Extract<DialogRequest, { kind: "cancelRun" }>
type DeleteRequest = Extract<DialogRequest, { kind: "deleteRun" }>

export function CancelRunConfirm({
  request,
  onOpenChange,
}: {
  request: CancelRequest
  onOpenChange: (open: boolean) => void
}) {
  const cancelRun = useCancelRun()
  return (
    <ConfirmDialog
      title="Cancel run?"
      description={`“${request.label}” will be stopped. Work already done is kept.`}
      confirmLabel="Cancel run"
      cancelLabel="Keep running"
      onConfirm={() =>
        cancelRun
          .mutateAsync(request.id)
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}

export function DeleteRunConfirm({
  request,
  onOpenChange,
  onDeleted,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
  /** Called once the delete resolves, before the dialog closes. */
  onDeleted?: () => void
}) {
  const remove = useDeleteRun()
  return (
    <ConfirmDialog
      title="Delete run?"
      description={`“${request.label}”, its record and its outputs are removed permanently.`}
      confirmLabel="Delete run"
      cancelLabel="Keep run"
      onConfirm={() =>
        remove
          .mutateAsync({ id: request.id, admin: request.admin })
          .then(() => {
            onDeleted?.()
            onOpenChange(false)
          })
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}
