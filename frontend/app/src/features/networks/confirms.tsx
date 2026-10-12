import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteNetwork } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type DeleteRequest = Extract<DialogRequest, { kind: "deleteNetwork" }>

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
      description={`“${request.label}” and its stored record will be permanently deleted.`}
      confirmLabel="Delete network"
      cancelLabel="Keep network"
      // The stored record goes too, so this takes more than the row it was raised from.
      confirmPhrase={request.label}
      onConfirm={() =>
        remove
          .mutateAsync({ projectId: request.projectId, path: request.path })
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}
