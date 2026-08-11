import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteUser } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type DeleteRequest = Extract<DialogRequest, { kind: "deleteUser" }>

export function DeleteUserConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteUser()
  return (
    <ConfirmDialog
      title="Delete user?"
      description={`“${request.label}” loses access immediately.`}
      onConfirm={() => remove.mutate(request.id)}
      onOpenChange={onOpenChange}
    />
  )
}
