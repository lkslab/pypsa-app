import { lazy, Suspense, useEffect, useState } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate, useParams } from "react-router"
import { CloudOff } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ErrorBoundary } from "@/components/ErrorBoundary"
import { Spinner } from "@/components/ui/spinner"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { AppShell } from "@/components/shell/AppShell"
import { NotFound } from "@/components/NotFound"
import { CommandPalette } from "@/components/palette/CommandPalette"
import { useSidebarState } from "@/components/shell/sidebar-state"
import { isSettingsSectionId } from "@/lib/settings-sections"
import { useAuth } from "@/stores/auth"
import { AuthProvider } from "@/stores/auth-provider"
import { openSettings } from "@/stores/dialogs"
import { useFirstChatHandoff } from "@/stores/first-chat-handoff"
import { useActiveSessions } from "@/features/assistant"
import { LoginPage, RegisterPage, SetupPage } from "@/features/auth"
import { useProjects } from "@/lib/api/queries"
import { queryClient } from "@/lib/api/query-client"

const ProjectsListPage = lazy(() => import("@/features/projects/ProjectsListPage"))
const WorkspaceShell = lazy(() => import("@/workspace/WorkspaceShell"))
const ProjectAssistantPanel = lazy(() => import("@/features/assistant/ProjectAssistantPanel"))
const AdminPage = lazy(() => import("@/features/admin/AdminPage"))
// Reaches past the assistant barrel directly so this import still gets its own
// code-split chunk, like the pages above.
const NewChatComposer = lazy(() =>
  import("@/features/assistant/NewChatComposer").then((m) => ({ default: m.NewChatComposer })),
)

function Unreachable() {
  return (
    <div className="flex h-full items-center justify-center p-8">
      <div className="flex max-w-sm flex-col items-start gap-4">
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

/** Auth gate around the shell. Pages render into the shell's outlet. */
function RootLayout() {
  const { mode, setupRequired } = useAuth()
  const { pathname, search } = useLocation()
  const toggleSidebar = useSidebarState((s) => s.toggleSidebar)
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)
  const host = { toggleSidebar, selectSession: setActiveSession }

  if (mode === "loading") return <Spinner />
  if (mode === "error") return <Unreachable />
  // No admin exists yet, so nothing in the shell is reachable before setup.
  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "anonymous") {
    return <Navigate to={`/login?next=${encodeURIComponent(pathname + search)}`} replace />
  }

  return (
    <>
      <AppShell />
      <CommandPalette host={host} />
    </>
  )
}

/**
 * The zero-projects composer shows once `useProjects` + agent readiness say
 * so, freshly re-derived every render — until a send begins (`engaged`,
 * latched from the composer's own `onSendingChange(true)` and never cleared
 * while this route stays mounted): the first send's own project creation
 * invalidates the projects query, and a plain mirror of "sending" would drop
 * the moment that refetch flips total to one, whether the send succeeds
 * (racing the navigate below) or fails (unmounting the composer with the
 * typed message still on it, stranding the user next to an orphan project).
 * Once engaged, only navigating away from this route ends the composer.
 */
function IndexRoute() {
  const { agent } = useAuth()
  const navigate = useNavigate()
  const { data, isLoading, isError } = useProjects()
  const setHandoff = useFirstChatHandoff((s) => s.set)
  const [engaged, setEngaged] = useState(false)

  const showComposer =
    engaged || (!isLoading && !isError && agent === "ready" && (data?.meta.total ?? 0) === 0)

  if (showComposer) {
    return (
      <NewChatComposer
        onSendingChange={(sending) => {
          if (sending) setEngaged(true)
        }}
        onStarted={(sessionId, message, projectId) => {
          setHandoff({ projectId, sessionId, message })
          navigate(`/projects/${projectId}`)
        }}
      />
    )
  }
  if (isLoading) return null
  return <Navigate to="/projects" replace />
}

/** Lands /settings and /settings/:section on home with the Settings dialog open. */
function SettingsRedirect() {
  const { section } = useParams()
  useEffect(() => {
    openSettings(isSettingsSectionId(section) ? section : section ? "general" : undefined)
  }, [section])
  return <Navigate to="/" replace />
}

/**
 * The route table, exported for tests — BrowserRouter is the app's own concern.
 * The boundary sits below App()'s Suspense, where a rejected lazy chunk import
 * surfaces, so a stale chunk after a deploy is caught too; keyed by pathname so
 * navigating away from a crashed route retries instead of pinning the surface.
 */
export function AppRoutes() {
  const { pathname } = useLocation()
  return (
    <ErrorBoundary resetKey={pathname}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/setup" element={<SetupPage />} />
        <Route element={<RootLayout />}>
          <Route index element={<IndexRoute />} />
          <Route path="projects" element={<ProjectsListPage />} />
          <Route path="projects/:projectId/*" element={
              <WorkspaceShell
                chat={(projectId, { fill }) => (
                  <ProjectAssistantPanel projectId={projectId} fill={fill} />
                )}
              />
            } />
          <Route path="settings" element={<SettingsRedirect />} />
          <Route path="settings/:section" element={<SettingsRedirect />} />
          <Route path="admin" element={<Navigate to="/admin/users" replace />} />
          <Route path="admin/:resource" element={<AdminPage />} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </ErrorBoundary>
  )
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <TooltipProvider delay={300}>
          <BrowserRouter>
            <Suspense fallback={<Spinner />}>
              <AppRoutes />
            </Suspense>
          </BrowserRouter>
          <Toaster position="bottom-right" closeButton richColors duration={8000} />
        </TooltipProvider>
      </AuthProvider>
    </QueryClientProvider>
  )
}
