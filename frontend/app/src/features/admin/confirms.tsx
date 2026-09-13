import { useState } from "react"
import { ConfirmDialog } from "@/components/ConfirmDialog"
import { errorMessage } from "@/lib/api/client"
import { useAdminDeleteSession, useAdminUserStats, useDeleteUser } from "@/lib/api/queries"
import { formatBytes } from "@/lib/format"
import type { DialogRequest } from "@/stores/dialogs"

type DeleteRequest = Extract<DialogRequest, { kind: "deleteUser" }>

const plural = (n: number, word: string) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`

export function DeleteUserConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteUser()
  // Every owner FK cascades, so this is not a deactivation. Read what the user
  // owns and say it, rather than letting "loses access" imply it is reversible.
  const { data: stats, isLoading } = useAdminUserStats(request.id)
  // A sole project owner refuses the delete with a 409 naming the count; that
  // detail has to reach the dialog itself, not just a toast, since the dialog
  // is what stays open.
  const [refusal, setRefusal] = useState<string | null>(null)

  const owned: string[] = []
  if (stats?.networks_count) owned.push(plural(stats.networks_count, "network"))
  if (stats?.runs_total) owned.push(plural(stats.runs_total, "run"))

  const consequence = isLoading
    ? "Checking what this account owns…"
    : owned.length
      ? `This also permanently deletes everything “${request.label}” owns: ${owned.join(" and ")}${
          stats?.total_storage_bytes ? ` (${formatBytes(stats.total_storage_bytes)})` : ""
        }, along with their reports. Public networks other people rely on go too. This cannot be undone.`
      : `“${request.label}” owns no networks or runs. Their account and reports are removed permanently.`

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
      // Gate the destructive case only; deleting an empty account is cheap.
      confirmPhrase={owned.length ? request.label : undefined}
      // Until the stats land there is no phrase to type, which would leave the gate open.
      disabled={isLoading}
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

/**
 * Admin-only: another user's assistant session. Unlike the owner's own
 * SessionHistory delete (a one-click affordance over their own chats), this
 * destroys someone else's conversation and its messages, so it gets the same
 * confirm gate as every other admin-only delete.
 */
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
