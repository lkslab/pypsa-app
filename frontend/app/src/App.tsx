import { lazy, Suspense, useRef } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from "react-router"
import { CloudOff } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { AppShell } from "@/components/shell/AppShell"
import { NotFound } from "@/components/shell/NotFound"
import { CommandPalette } from "@/components/palette/CommandPalette"
import { useAuth } from "@/stores/auth"
import { AuthProvider } from "@/stores/auth-provider"
import { useFirstChatHandoff } from "@/stores/first-chat-handoff"
import { LoginPage, RegisterPage, SetupPage } from "@/features/auth"
import { useProjects } from "@/lib/api/queries"
import { queryClient } from "@/lib/api/query-client"

const ProjectsListPage = lazy(() => import("@/features/projects/ProjectsListPage"))
const WorkspaceShell = lazy(() => import("@/features/workspace/WorkspaceShell"))
const SettingsPage = lazy(() => import("@/features/settings/SettingsPage"))
const AdminPage = lazy(() => import("@/features/admin/AdminPage"))
// Named export, not a page default: wrapped for `lazy`, same code-splitting the
// pages above get, since this is the one caller reaching outside the assistant
// barrel (`features/assistant/index.ts`'s own comment explains why).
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
      <CommandPalette />
    </>
  )
}

/**
 * The index route. Nothing while the project count is still loading, so the
 * redirect below never flashes before a project-less account's first list
 * fetch lands; a failed fetch falls through to that same redirect rather
 * than strand the reader on a blank page. Zero projects with the assistant
 * ready get the project-less composer, full width, instead: the first send
 * creates the project (the backend's own "Untitled project N" placeholder)
 * and its session, hands the trio to the new project's own panel through the
 * handoff store, and lands there. That first send's own project creation
 * invalidates the project list this route reads, which would otherwise flip
 * the count to one and unmount the composer while its session create is
 * still in flight — `showComposer` makes the choice stick for the rest of
 * this mount once made, immune to a refetch racing the send. Otherwise the
 * plain projects redirect, which is what an account with projects — and
 * every e2e journey — still lands on.
 */
function IndexRoute() {
  const { agent } = useAuth()
  const navigate = useNavigate()
  const { data, isLoading, isError } = useProjects()
  const setHandoff = useFirstChatHandoff((s) => s.set)
  const showComposer = useRef(false)

  if (!showComposer.current && !isLoading && !isError && agent === "ready" && (data?.meta.total ?? 0) === 0) {
    showComposer.current = true
  }

  if (showComposer.current) {
    return (
      <NewChatComposer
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

/** The route table, exported for tests — BrowserRouter is the app's own concern. */
export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/register" element={<RegisterPage />} />
      <Route path="/setup" element={<SetupPage />} />
      <Route element={<RootLayout />}>
        <Route index element={<IndexRoute />} />
        <Route path="projects" element={<ProjectsListPage />} />
        <Route path="projects/:projectId/*" element={<WorkspaceShell />} />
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
