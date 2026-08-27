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
      onConfirm={() => cancelRun.mutate(request.id)}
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
      onConfirm={() => remove.mutate({ id: request.id, admin: request.admin })}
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
      destructive={false}
      onConfirm={() => setVisibility.mutate({ id: request.id, visibility: "public" })}
      onOpenChange={onOpenChange}
    />
  )
}
