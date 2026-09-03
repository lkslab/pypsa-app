/**
 * Which dialog each request kind opens — the third shell -> feature seam, beside
 * editor-content.ts for tabs and tools/registry.tsx for tools. List pages, dock
 * tools, the palette and the admin page all raise the same request through
 * stores/dialogs.ts and get the same wording and effects.
 *
 * This is also the only reason components/shell depends on features/, which is
 * why it sits in its own module rather than inside a layout component.
 */
import { lazy, Suspense } from "react"
import { useDialogStore } from "@/stores/dialogs"

const UploadNetworkDialog = lazy(() =>
  import("@/features/networks/dialogs").then((m) => ({ default: m.UploadNetworkDialog })),
)
const RenameNetworkDialog = lazy(() =>
  import("@/features/networks/dialogs").then((m) => ({ default: m.RenameNetworkDialog })),
)
const DeleteNetworkConfirm = lazy(() =>
  import("@/features/networks/confirms").then((m) => ({ default: m.DeleteNetworkConfirm })),
)
const PublishNetworkConfirm = lazy(() =>
  import("@/features/networks/confirms").then((m) => ({ default: m.PublishNetworkConfirm })),
)
const CreateRunDialog = lazy(() =>
  import("@/features/runs/CreateRunDialog").then((m) => ({ default: m.CreateRunDialog })),
)
const CancelRunConfirm = lazy(() =>
  import("@/features/runs/confirms").then((m) => ({ default: m.CancelRunConfirm })),
)
const DeleteRunConfirm = lazy(() =>
  import("@/features/runs/confirms").then((m) => ({ default: m.DeleteRunConfirm })),
)
const PublishRunConfirm = lazy(() =>
  import("@/features/runs/confirms").then((m) => ({ default: m.PublishRunConfirm })),
)
const DeleteReportConfirm = lazy(() =>
  import("@/features/reports/confirms").then((m) => ({ default: m.DeleteReportConfirm })),
)
const DiscardEditsConfirm = lazy(() =>
  import("@/features/reports/confirms").then((m) => ({ default: m.DiscardEditsConfirm })),
)
const NewProjectDialog = lazy(() =>
  import("@/features/projects/dialogs").then((m) => ({ default: m.NewProjectDialog })),
)
const OpenLocalDialog = lazy(() =>
  import("@/features/projects/dialogs").then((m) => ({ default: m.OpenLocalDialog })),
)
const EditProjectDialog = lazy(() =>
  import("@/features/projects/dialogs").then((m) => ({ default: m.EditProjectDialog })),
)
const DeleteProjectDialog = lazy(() =>
  import("@/features/projects/dialogs").then((m) => ({ default: m.DeleteProjectDialog })),
)
const AssignToPublicProjectConfirm = lazy(() =>
  import("@/features/projects/confirms").then((m) => ({ default: m.AssignToPublicProjectConfirm })),
)
const DeleteUserConfirm = lazy(() =>
  import("@/features/admin/confirms").then((m) => ({ default: m.DeleteUserConfirm })),
)
const DeleteServiceAccountConfirm = lazy(() =>
  import("@/features/admin/confirms").then((m) => ({ default: m.DeleteServiceAccountConfirm })),
)
const CreateUserDialog = lazy(() =>
  import("@/features/admin/dialogs").then((m) => ({ default: m.CreateUserDialog })),
)
const ResetPasswordDialog = lazy(() =>
  import("@/features/admin/dialogs").then((m) => ({ default: m.ResetPasswordDialog })),
)
const CreateServiceAccountDialog = lazy(() =>
  import("@/features/admin/dialogs").then((m) => ({ default: m.CreateServiceAccountDialog })),
)
const EditServiceAccountBackendsDialog = lazy(() =>
  import("@/features/admin/dialogs").then((m) => ({ default: m.EditServiceAccountBackendsDialog })),
)

/** Every app dialog and confirm, mounted once. */
export function AppDialogs() {
  const open = useDialogStore((s) => s.open)
  const close = useDialogStore((s) => s.close)
  const onOpenChange = (o: boolean) => !o && close()

  return (
    <Suspense fallback={null}>
      {open?.kind === "uploadNetwork" && (
        <UploadNetworkDialog open onOpenChange={onOpenChange} initialFile={open.file} />
      )}
      {open?.kind === "newRun" && (
        <CreateRunDialog open initial={open.initial} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "renameNetwork" && (
        <RenameNetworkDialog network={open.network} open onOpenChange={onOpenChange} />
      )}
      {open?.kind === "deleteNetwork" && (
        <DeleteNetworkConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "publishNetwork" && (
        <PublishNetworkConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "deleteRun" && <DeleteRunConfirm request={open} onOpenChange={onOpenChange} />}
      {open?.kind === "publishRun" && <PublishRunConfirm request={open} onOpenChange={onOpenChange} />}
      {open?.kind === "cancelRun" && <CancelRunConfirm request={open} onOpenChange={onOpenChange} />}
      {open?.kind === "deleteReport" && (
        <DeleteReportConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "discardTab" && (
        <DiscardEditsConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "deleteUser" && <DeleteUserConfirm request={open} onOpenChange={onOpenChange} />}
      {open?.kind === "createUser" && <CreateUserDialog open onOpenChange={onOpenChange} />}
      {open?.kind === "resetPassword" && (
        <ResetPasswordDialog request={open} open onOpenChange={onOpenChange} />
      )}
      {open?.kind === "createServiceAccount" && (
        <CreateServiceAccountDialog open onOpenChange={onOpenChange} />
      )}
      {open?.kind === "editServiceAccountBackends" && (
        <EditServiceAccountBackendsDialog request={open} open onOpenChange={onOpenChange} />
      )}
      {open?.kind === "deleteServiceAccount" && (
        <DeleteServiceAccountConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "new-project" && <NewProjectDialog open onOpenChange={onOpenChange} />}
      {open?.kind === "open-local" && <OpenLocalDialog open onOpenChange={onOpenChange} />}
      {open?.kind === "edit-project" && (
        <EditProjectDialog projectId={open.projectId} open onOpenChange={onOpenChange} />
      )}
      {open?.kind === "delete-project" && (
        <DeleteProjectDialog projectId={open.projectId} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "assignToPublicProject" && (
        <AssignToPublicProjectConfirm request={open} onOpenChange={onOpenChange} />
      )}
    </Suspense>
  )
}
