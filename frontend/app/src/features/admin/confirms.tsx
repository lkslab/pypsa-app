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
  // The personal project cascades away with the account; shared projects and
  // networks the user could reach stay. A project they own alone (not their
  // personal one) refuses the delete instead (the 409 below).
  const consequence = `“${request.label}”’s personal project and everything in it will be deleted. Projects they share with others stay, and a project they own alone blocks the delete until it is transferred or deleted.`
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
