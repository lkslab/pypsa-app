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
      description={`“${request.label}” and its stored file will be permanently deleted.`}
      onConfirm={() => remove.mutate({ id: request.id, admin: request.admin })}
      onOpenChange={onOpenChange}
    />
  )
}
