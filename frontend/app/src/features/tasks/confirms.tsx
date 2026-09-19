import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useCancelTask } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type CancelTaskRequest = Extract<DialogRequest, { kind: "cancelTask" }>

export function CancelTaskConfirm({
  request,
  onOpenChange,
}: {
  request: CancelTaskRequest
  onOpenChange: (open: boolean) => void
}) {
  const cancelTask = useCancelTask()
  return (
    <ConfirmDialog
      title="Cancel task?"
      description={`“${request.label}” will be stopped.`}
      confirmLabel="Cancel task"
      cancelLabel="Keep running"
      onConfirm={() =>
        cancelTask
          .mutateAsync(request.id)
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}
