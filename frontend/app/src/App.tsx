import { lazy, Suspense } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, matchPath, Navigate, Route, Routes, useLocation } from "react-router"
import { CloudOff, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { AppShell } from "@/components/shell/AppShell"
import { NotFound } from "@/components/shell/NotFound"
import { CommandPalette } from "@/components/palette/CommandPalette"
import { AuthProvider, useAuth } from "@/stores/auth"
import LoginPage from "@/features/auth/LoginPage"
import RegisterPage from "@/features/auth/RegisterPage"
import SetupPage from "@/features/auth/SetupPage"
import { queryClient } from "@/lib/api/query-client"

const NetworksListPage = lazy(() => import("@/features/networks/NetworksListPage"))
const NetworkPage = lazy(() => import("@/features/networks/NetworkPage"))
const ProjectsListPage = lazy(() => import("@/features/projects/ProjectsListPage"))
const RunsListPage = lazy(() => import("@/features/runs/RunsListPage"))
const RunDetailPage = lazy(() => import("@/features/runs/RunDetailPage"))
const WorkspaceShell = lazy(() => import("@/features/workspace/WorkspaceShell"))
const SettingsPage = lazy(() => import("@/features/settings/SettingsPage"))
const AdminPage = lazy(() => import("@/features/admin/AdminPage"))

function Splash() {
  return (
    <div className="flex h-full items-center justify-center">
      <Loader2 className="size-6 animate-spin text-muted-foreground" />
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

/**
 * The workspace used to live at /workspace, before projects gave it an address
 * of its own. An old network link lands on its standalone page. A report has no
 * standalone page any more, so it falls through to the projects list.
 */
function LegacyWorkspaceRedirect() {
  const { pathname, search } = useLocation()
  const network = matchPath("/workspace/networks/:networkId", pathname)
  if (network) return <Navigate to={`/networks/${network.params.networkId}${search}`} replace />
  return <Navigate to="/projects" replace />
}

/** Auth gate around the shell. Pages render into the shell's outlet. */
function RootLayout() {
  const { mode, setupRequired } = useAuth()
  const { pathname, search } = useLocation()

  if (mode === "loading") return <Splash />
  if (mode === "error") return <Unreachable />
  // No admin exists yet, so nothing in the shell is reachable before setup.
  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "anonymous") {
    return <Navigate to={`/login?next=${encodeURIComponent(pathname + search)}`} replace />
  }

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
      <Route path="/register" element={<RegisterPage />} />
      <Route path="/setup" element={<SetupPage />} />
      <Route element={<RootLayout />}>
        <Route index element={<Navigate to="/projects" replace />} />
        <Route path="networks" element={<NetworksListPage />} />
        <Route path="networks/:networkId" element={<NetworkPage />} />
        <Route path="runs" element={<RunsListPage />} />
        <Route path="runs/:runId" element={<RunDetailPage />} />
        <Route path="projects" element={<ProjectsListPage />} />
        <Route path="projects/:projectId/*" element={<WorkspaceShell />} />
        <Route path="workspace/*" element={<LegacyWorkspaceRedirect />} />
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
          <Toaster position="bottom-right" closeButton richColors duration={8000} />
        </TooltipProvider>
      </AuthProvider>
    </QueryClientProvider>
  )
}
