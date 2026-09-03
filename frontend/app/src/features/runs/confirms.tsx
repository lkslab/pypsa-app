import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useCancelRun, useDeleteRun, useSetRunVisibility } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type CancelRequest = Extract<DialogRequest, { kind: "cancelRun" }>
type DeleteRequest = Extract<DialogRequest, { kind: "deleteRun" }>
type PublishRequest = Extract<DialogRequest, { kind: "publishRun" }>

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
      onConfirm={() =>
        remove
          .mutateAsync({ id: request.id, admin: request.admin })
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}

/** Mirrors PublishNetworkConfirm: the same pause for the same kind of exposure. */
export function PublishRunConfirm({
  request,
  onOpenChange,
}: {
  request: PublishRequest
  onOpenChange: (open: boolean) => void
}) {
  const setVisibility = useSetRunVisibility()
  return (
    <ConfirmDialog
      title="Make run public?"
      description={`Everyone signed in to this server will be able to open “${request.label}”. You can make it private again at any time.`}
      confirmLabel="Make public"
      cancelLabel="Keep private"
      destructive={false}
      onConfirm={() =>
        setVisibility
          .mutateAsync({ id: request.id, visibility: "public" })
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}
