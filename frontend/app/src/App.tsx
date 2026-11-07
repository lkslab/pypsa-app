import { lazy, Suspense } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Spinner } from "@/components/ui/spinner"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { RootLayout } from "@/shell"
import { NotFound } from "@/components/NotFound"
import { AuthProvider } from "@/stores/auth-provider"
import { LoginPage, RegisterPage, SetupPage } from "@/features/auth"
import { queryClient } from "@/lib/api/query-client"

const ProjectsListPage = lazy(() => import("@/features/projects/ProjectsListPage"))
const WorkspaceShell = lazy(() => import("@/workspace/WorkspaceShell"))
const ProjectAssistantPanel = lazy(() => import("@/features/assistant/ProjectAssistantPanel"))
const AdminPage = lazy(() => import("@/features/admin/AdminPage"))
const Landing = lazy(() => import("@/features/assistant/Landing"))

/**
 * The route table, exported for tests — BrowserRouter is the app's own concern.
 * The boundary sits below App()'s Suspense, where a rejected lazy chunk import
 * surfaces, so a stale chunk after a deploy is caught too; keyed by pathname so
 * navigating away from a crashed route retries instead of pinning the surface.
 */
export function AppRoutes() {
  const { pathname } = useLocation()
  return (
    <QueryBoundary resetKey={pathname}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/setup" element={<SetupPage />} />
        <Route element={<RootLayout />}>
          <Route index element={<Landing />} />
          <Route path="projects" element={<ProjectsListPage />} />
          <Route
            path="projects/:projectId/*"
            element={
              <WorkspaceShell
                chat={(projectId, { fill }) => (
                  <ProjectAssistantPanel projectId={projectId} fill={fill} />
                )}
              />
            }
          />
          <Route path="admin" element={<Navigate to="/admin/users" replace />} />
          <Route path="admin/:resource" element={<AdminPage />} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </QueryBoundary>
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
