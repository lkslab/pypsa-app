import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useAssignProject } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type AssignToPublicProjectRequest = Extract<DialogRequest, { kind: "assignToPublicProject" }>

/** A project decides the reach of what it holds, so handing a private object to a public project is a publish. */
export function AssignToPublicProjectConfirm({
  request,
  onOpenChange,
}: {
  request: AssignToPublicProjectRequest
  onOpenChange: (open: boolean) => void
}) {
  const assign = useAssignProject()
  return (
    <ConfirmDialog
      title="Add to a public project?"
      description={`“${request.project.name}” is public, so this ${request.memberKind} becomes public via the project and everyone signed in to this server will be able to open it.`}
      confirmLabel="Add to project"
      cancelLabel="Keep private"
      destructive={false}
      onConfirm={() =>
        assign
          .mutateAsync({ kind: request.memberKind, id: request.objectId, projectId: request.project.id })
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}
