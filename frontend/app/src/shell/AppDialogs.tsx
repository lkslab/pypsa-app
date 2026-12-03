/**
 * Which dialog each request kind opens — the third shell -> feature seam, beside
 * workspace/kinds.ts for tabs and tools/registry.tsx for tools. List pages, dock
 * tools, the palette and the admin page all raise the same request through
 * stores/dialogs.ts and get the same wording and effects.
 *
 * This is also the only reason shell depends on features/, which is
 * why it sits in its own module rather than inside a layout component.
 */
import { lazy, Suspense, type ReactNode } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import { useAuth } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"

const UploadNetworkDialog = lazy(() =>
  import("@/features/networks/dialogs").then((m) => ({ default: m.UploadNetworkDialog })),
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
const DiscardEditsConfirm = lazy(() =>
  import("@/features/reports/confirms").then((m) => ({ default: m.DiscardEditsConfirm })),
)
const InsertChartDialog = lazy(() =>
  import("@/features/reports/InsertChartDialog").then((m) => ({ default: m.InsertChartDialog })),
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
const UserWalletDialog = lazy(() =>
  import("@/features/admin/dialogs").then((m) => ({ default: m.UserWalletDialog })),
)
const ResetPasswordDialog = lazy(() =>
  import("@/features/admin/dialogs").then((m) => ({ default: m.ResetPasswordDialog })),
)
const BackendAllowlistDialog = lazy(() =>
  import("@/features/admin/BackendAllowlistDialog").then((m) => ({
    default: m.BackendAllowlistDialog,
  })),
)
const FeedbackDialog = lazy(() =>
  import("@/features/feedback/FeedbackDialog").then((m) => ({ default: m.FeedbackDialog })),
)
const SettingsDialog = lazy(() =>
  import("@/features/settings/SettingsDialog").then((m) => ({ default: m.SettingsDialog })),
)

/**
 * A dialog reads before it renders its own `Dialog`, so a failed read would
 * draw its fallback in the app layout with nothing to dismiss it. The fallback
 * goes into a minimal open dialog whose close clears the store entry.
 */
function DialogBoundary({
  onOpenChange,
  children,
}: {
  onOpenChange: (open: boolean) => void
  children: ReactNode
}) {
  return (
    <QueryBoundary
      frame={(fallback) => (
        <Dialog open onOpenChange={onOpenChange}>
          <DialogContent>
            <DialogTitle className="sr-only">Unavailable</DialogTitle>
            {fallback}
          </DialogContent>
        </Dialog>
      )}
    >
      {children}
    </QueryBoundary>
  )
}

/** Every app dialog and confirm, mounted once. */
export function AppDialogs() {
  const open = useDialogStore((s) => s.open)
  const close = useDialogStore((s) => s.close)
  const { localFiles } = useAuth()
  const onOpenChange = (o: boolean) => !o && close()

  return (
    <Suspense fallback={null}>
      {open?.kind === "upload-network" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <UploadNetworkDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "delete-network" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <DeleteNetworkConfirm request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "delete-run" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <DeleteRunConfirm request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "cancel-run" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <CancelRunConfirm request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "delete-report" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <DeleteReportConfirm request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "insert-chart" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <InsertChartDialog
            projectId={open.projectId}
            insert={open.insert}
            open
            onOpenChange={onOpenChange}
          />
        </DialogBoundary>
      )}
      {open?.kind === "discard-tab" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <DiscardEditsConfirm request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "delete-user" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <DeleteUserConfirm request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "delete-session" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <DeleteSessionConfirm request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "create-user" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <CreateUserDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "reset-password" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <ResetPasswordDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "user-wallet" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <UserWalletDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "backend-allowlist" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <BackendAllowlistDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "open-local" && localFiles && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <OpenLocalDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "edit-project" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <EditProjectDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "delete-project" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <DeleteProjectDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "feedback" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <FeedbackDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
      {open?.kind === "settings" && (
        <DialogBoundary onOpenChange={onOpenChange}>
          <SettingsDialog request={open} onOpenChange={onOpenChange} />
        </DialogBoundary>
      )}
    </Suspense>
  )
}
