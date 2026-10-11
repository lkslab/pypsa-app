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
const CancelRunConfirm = lazy(() =>
  import("@/features/runs/confirms").then((m) => ({ default: m.CancelRunConfirm })),
)
const DeleteRunConfirm = lazy(() =>
  import("@/features/runs/confirms").then((m) => ({ default: m.DeleteRunConfirm })),
)
const DeleteReportConfirm = lazy(() =>
  import("@/features/reports/confirms").then((m) => ({ default: m.DeleteReportConfirm })),
)
const SwapNetworkDialog = lazy(() =>
  import("@/features/reports/SwapNetworkDialog").then((m) => ({ default: m.SwapNetworkDialog })),
)
const DiscardEditsConfirm = lazy(() =>
  import("@/features/reports/confirms").then((m) => ({ default: m.DiscardEditsConfirm })),
)
const InsertChartDialog = lazy(() =>
  import("@/features/reports/InsertChartDialog").then((m) => ({ default: m.InsertChartDialog })),
)
const InsertFigureDialog = lazy(() =>
  import("@/features/reports/InsertFigureDialog").then((m) => ({ default: m.InsertFigureDialog })),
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
const DeleteUserConfirm = lazy(() =>
  import("@/features/admin/confirms").then((m) => ({ default: m.DeleteUserConfirm })),
)
const DeleteSessionConfirm = lazy(() =>
  import("@/features/admin/confirms").then((m) => ({ default: m.DeleteSessionConfirm })),
)
const CreateUserDialog = lazy(() =>
  import("@/features/admin/dialogs").then((m) => ({ default: m.CreateUserDialog })),
)
const ResetPasswordDialog = lazy(() =>
  import("@/features/admin/dialogs").then((m) => ({ default: m.ResetPasswordDialog })),
)
const BackendAllowlistDialog = lazy(() =>
  import("@/features/admin/BackendAllowlistDialog").then((m) => ({ default: m.BackendAllowlistDialog })),
)
const FeedbackDialog = lazy(() =>
  import("@/features/feedback/FeedbackDialog").then((m) => ({ default: m.FeedbackDialog })),
)
const SettingsDialog = lazy(() =>
  import("@/features/settings/SettingsDialog").then((m) => ({ default: m.SettingsDialog })),
)

/** Every app dialog and confirm, mounted once. */
export function AppDialogs() {
  const open = useDialogStore((s) => s.open)
  const close = useDialogStore((s) => s.close)
  const onOpenChange = (o: boolean) => !o && close()

  return (
    <Suspense fallback={null}>
      {open?.kind === "uploadNetwork" && (
        <UploadNetworkDialog
          open
          onOpenChange={onOpenChange}
          initialFile={open.file}
          projectId={open.projectId}
        />
      )}
      {open?.kind === "renameNetwork" && (
        <RenameNetworkDialog network={open.network} open onOpenChange={onOpenChange} />
      )}
      {open?.kind === "deleteNetwork" && (
        <DeleteNetworkConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "deleteRun" && <DeleteRunConfirm request={open} onOpenChange={onOpenChange} />}
      {open?.kind === "cancelRun" && <CancelRunConfirm request={open} onOpenChange={onOpenChange} />}
      {open?.kind === "deleteReport" && (
        <DeleteReportConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "swapNetwork" && (
        <SwapNetworkDialog
          projectId={open.projectId}
          plotNetworks={open.plotNetworks}
          swap={open.swap}
          open
          onOpenChange={onOpenChange}
        />
      )}
      {open?.kind === "insertChart" && (
        <InsertChartDialog
          projectId={open.projectId}
          insert={open.insert}
          open
          onOpenChange={onOpenChange}
        />
      )}
      {open?.kind === "insertFigure" && (
        <InsertFigureDialog
          projectId={open.projectId}
          insert={open.insert}
          open
          onOpenChange={onOpenChange}
        />
      )}
      {open?.kind === "discardTab" && (
        <DiscardEditsConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "deleteUser" && <DeleteUserConfirm request={open} onOpenChange={onOpenChange} />}
      {open?.kind === "deleteSession" && (
        <DeleteSessionConfirm request={open} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "createUser" && <CreateUserDialog open onOpenChange={onOpenChange} />}
      {open?.kind === "resetPassword" && (
        <ResetPasswordDialog request={open} open onOpenChange={onOpenChange} />
      )}
      {open?.kind === "backendAllowlist" && (
        <BackendAllowlistDialog backendId={open.id} label={open.label} open onOpenChange={onOpenChange} />
      )}
      {open?.kind === "open-local" && <OpenLocalDialog open onOpenChange={onOpenChange} />}
      {open?.kind === "edit-project" && (
        <EditProjectDialog
          projectId={open.projectId}
          tab={open.tab}
          open
          onOpenChange={onOpenChange}
        />
      )}
      {open?.kind === "delete-project" && (
        <DeleteProjectDialog projectId={open.projectId} onOpenChange={onOpenChange} />
      )}
      {open?.kind === "feedback" && <FeedbackDialog open onOpenChange={onOpenChange} />}
      {open?.kind === "settings" && (
        <SettingsDialog section={open.section} open onOpenChange={onOpenChange} />
      )}
    </Suspense>
  )
}
