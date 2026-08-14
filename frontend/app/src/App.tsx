import { lazy, Suspense } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Navigate, Route, Routes, useLocation, useParams } from "react-router"
import { Clock, CloudOff, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { AppShell } from "@/components/shell/AppShell"
import { NotFound } from "@/components/shell/NotFound"
import { CommandPalette } from "@/components/palette/CommandPalette"
import { AuthProvider, logout, useAuth } from "@/stores/auth"
import LoginPage from "@/features/auth/LoginPage"
import { queryClient } from "@/lib/api/query-client"

const NetworksListPage = lazy(() => import("@/features/networks/NetworksListPage"))
const RunsListPage = lazy(() => import("@/features/runs/RunsListPage"))
const RunDetailPage = lazy(() => import("@/features/runs/RunDetailPage"))
const ReportsListPage = lazy(() => import("@/features/reports/ReportsListPage"))
const ReportPage = lazy(() => import("@/features/reports/ReportPage"))
const WorkspaceShell = lazy(() => import("@/features/workspace/WorkspaceShell"))
const SettingsPage = lazy(() => import("@/features/settings/SettingsPage"))
const AdminPage = lazy(() => import("@/features/admin/AdminPage"))
const AssistantPage = lazy(() => import("@/features/assistant/AssistantPage"))

function Splash() {
  return (
    <div className="flex h-full items-center justify-center">
      <Loader2 className="size-6 animate-spin text-muted-foreground" />
    </div>
  )
}

function PendingApproval() {
  const { user } = useAuth()
  return (
    <div className="flex h-full items-center justify-center p-8">
      <div className="flex max-w-sm flex-col items-center gap-4 text-center">
        <Clock className="size-8 text-muted-foreground" />
        <div>
          <p className="font-medium">Your account is awaiting approval</p>
          <p className="text-sm text-muted-foreground">
            An administrator needs to approve {user?.username ?? "your account"} before you can use the app.
          </p>
        </div>
        <Button variant="outline" onClick={logout}>
          Sign out
        </Button>
      </div>
    </div>
  )
}

function Unreachable() {
  return (
    <div className="flex h-full items-center justify-center p-8">
      <div className="flex max-w-sm flex-col items-center gap-4 text-center">
        <CloudOff className="size-8 text-muted-foreground" />
        <div>
          <p className="font-medium">Cannot reach the server</p>
          <p className="text-sm text-muted-foreground">
            Your session could not be checked. The app may be restarting.
          </p>
        </div>
        <Button variant="outline" onClick={() => window.location.reload()}>
          Try again
        </Button>
      </div>
    </div>
  )
}

/** Pre-workspace network links carry their view params along into the workspace. */
function LegacyNetworkRedirect() {
  const { networkId } = useParams()
  const { search } = useLocation()
  return <Navigate to={`/workspace/networks/${networkId}${search}`} replace />
}

/** Auth gate around the shell. Pages render into the shell's outlet. */
function RootLayout() {
  const { mode } = useAuth()
  const { pathname, search } = useLocation()

  if (mode === "loading") return <Splash />
  if (mode === "error") return <Unreachable />
  if (mode === "anonymous") {
    return <Navigate to={`/login?next=${encodeURIComponent(pathname + search)}`} replace />
  }
  // An unapproved account can read nothing, so one screen beats a shell of 403s.
  if (mode === "pending") return <PendingApproval />

  return (
    <>
      <AppShell />
      <CommandPalette />
    </>
  )
}

/** The route table, exported for tests — BrowserRouter is the app's own concern. */
export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<RootLayout />}>
        <Route index element={<Navigate to="/networks" replace />} />
        <Route path="networks" element={<NetworksListPage />} />
        <Route path="networks/:networkId" element={<LegacyNetworkRedirect />} />
        <Route path="runs" element={<RunsListPage />} />
        <Route path="runs/:runId" element={<RunDetailPage />} />
        <Route path="reports" element={<ReportsListPage />} />
        <Route path="reports/:reportId" element={<ReportPage />} />
        <Route path="assistant" element={<AssistantPage />} />
        <Route path="assistant/:sessionId" element={<AssistantPage />} />
        <Route path="workspace/*" element={<WorkspaceShell />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="admin" element={<Navigate to="/admin/users" replace />} />
        <Route path="admin/:resource" element={<AdminPage />} />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  )
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <TooltipProvider delay={300}>
          <BrowserRouter>
            <Suspense fallback={<Splash />}>
              <AppRoutes />
            </Suspense>
          </BrowserRouter>
          <Toaster position="bottom-right" />
        </TooltipProvider>
      </AuthProvider>
    </QueryClientProvider>
  )
}
