import { useState } from "react"
import { ConfirmDialog } from "@/components/ConfirmDialog"
import { errorMessage } from "@/lib/api/client"
import { useAdminDeleteSession, useDeleteUser } from "@/lib/api/queries"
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
  // Ownership lives in project_members now, so deleting the account cascades
  // only their memberships and sessions; the projects and networks they could
  // reach stay. A sole-owner project refuses the delete instead (the 409 below).
  const consequence = `“${request.label}”’s account, sessions and project memberships are removed permanently. Projects and networks they had access to stay. This cannot be undone.`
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

/** Admin deleting another user's session, unlike the owner's one-click delete (the chat panel overflow menu or the sidebar chat-row context menu), needs a confirm gate since it destroys someone else's conversation. */
export function DeleteSessionConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteSessionRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useAdminDeleteSession()
  return (
    <ConfirmDialog
      title="Delete session?"
      description={`“${request.label}” and its messages are removed permanently.`}
      confirmLabel="Delete session"
      cancelLabel="Keep session"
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
