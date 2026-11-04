import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useCancelRun, useDeleteRun } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type CancelRequest = Extract<DialogRequest, { kind: "cancel-run" }>
type DeleteRequest = Extract<DialogRequest, { kind: "delete-run" }>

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
      action={() => cancelRun.mutateAsync(request.id)}
      onOpenChange={onOpenChange}
    />
  )
}

export function DeleteRunConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteRun()
  return (
    <ConfirmDialog
      title="Delete run?"
      description={`“${request.label}”, its record and its outputs are removed permanently.`}
      confirmLabel="Delete run"
      cancelLabel="Keep run"
      action={() => remove.mutateAsync({ id: request.id, admin: request.admin })}
      onOpenChange={onOpenChange}
    />
  )
}
