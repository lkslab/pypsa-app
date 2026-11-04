import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useAdminDeleteSession, useDeleteAgentSession, useDeleteUser } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type DeleteRequest = Extract<DialogRequest, { kind: "delete-user" }>

export function DeleteUserConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteUser()
  // Memberships and sessions elsewhere follow FK cascades. Content the user
  // created stays, now unattributed. A project they own alone refuses the
  // delete instead, and the dialog shows the 409 detail.
  const consequence = `“${request.label}”’s memberships and chats are removed. Content they created elsewhere stays, now unattributed, but a project they own alone blocks the delete until it is transferred or deleted.`
  return (
    <ConfirmDialog
      title="Delete user?"
      description={consequence}
      confirmLabel="Delete user"
      cancelLabel="Keep user"
      action={() => remove.mutateAsync(request.id)}
      onOpenChange={onOpenChange}
    />
  )
}

type DeleteSessionRequest = Extract<DialogRequest, { kind: "delete-session" }>

/** Shared confirm for deleting a chat, own or (`admin: true`) another user's. */
export function DeleteSessionConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteSessionRequest
  onOpenChange: (open: boolean) => void
}) {
  const removeOwn = useDeleteAgentSession()
  const removeAdmin = useAdminDeleteSession()
  const remove = request.admin ? removeAdmin : removeOwn
  return (
    <ConfirmDialog
      title="Delete chat?"
      description={`“${request.label}” and its messages are removed permanently.`}
      confirmLabel="Delete chat"
      cancelLabel="Keep chat"
      action={() => remove.mutateAsync(request.id)}
      onOpenChange={onOpenChange}
    />
  )
}
