import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteNetwork, useUpdateNetwork } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type DeleteRequest = Extract<DialogRequest, { kind: "deleteNetwork" }>
type PublishRequest = Extract<DialogRequest, { kind: "publishNetwork" }>

export function DeleteNetworkConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteNetwork()
  return (
    <ConfirmDialog
      title="Delete network?"
      description={`“${request.label}” and its stored file will be permanently deleted.`}
      confirmLabel="Delete network"
      cancelLabel="Keep network"
      // The stored file goes too, so this takes more than the row it was raised from.
      confirmPhrase={request.label}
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

/** Widening who can read something deserves the same pause a delete gets. */
export function PublishNetworkConfirm({
  request,
  onOpenChange,
}: {
  request: PublishRequest
  onOpenChange: (open: boolean) => void
}) {
  const update = useUpdateNetwork()
  return (
    <ConfirmDialog
      title="Make network public?"
      description={`Everyone signed in to this server will be able to open “${request.label}”. You can make it private again at any time.`}
      confirmLabel="Make public"
      cancelLabel="Keep private"
      destructive={false}
      onConfirm={() =>
        update
          .mutateAsync({ id: request.id, visibility: "public" })
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}
