import { useState } from "react"
import { ConfirmDialog } from "@/components/ConfirmDialog"
import { errorMessage } from "@/lib/api/client"
import { useAdminDeleteSession, useDeleteAgentSession, useDeleteUser } from "@/lib/api/queries"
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
  // Memberships and sessions elsewhere follow FK cascades. Content the user
  // created stays, now unattributed. A project they own alone refuses the
  // delete instead (the 409 below).
  const consequence = `“${request.label}”’s memberships and chats are removed. Content they created elsewhere stays, now unattributed, but a project they own alone blocks the delete until it is transferred or deleted.`
  // A sole-owner refusal's 409 detail renders in the dialog, not a toast, since the dialog stays open.
  const [refusal, setRefusal] = useState<string | null>(null)

  return (
    <ConfirmDialog
      title="Delete user?"
      description={
        <>
          {consequence}
          {refusal && <span className="mt-2 block text-destructive">{refusal}</span>}
        </>
      }
      confirmLabel="Delete user"
      cancelLabel="Keep user"
      onConfirm={() => {
        setRefusal(null)
        return remove
          .mutateAsync(request.id)
          .then(() => onOpenChange(false))
          .catch((err: unknown) => setRefusal(errorMessage(err)))
      }}
      onOpenChange={onOpenChange}
    />
  )
}

type DeleteSessionRequest = Extract<DialogRequest, { kind: "deleteSession" }>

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
      onConfirm={() =>
        remove
          .mutateAsync(request.id)
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}
