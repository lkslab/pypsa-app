import { Suspense } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router"
import { Clock, CloudOff, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { Workbench } from "@/components/shell/Workbench"
import { CommandPalette } from "@/components/palette/CommandPalette"
import { AuthProvider, logout, useAuth } from "@/stores/auth"
import LoginPage from "@/features/auth/LoginPage"
import { queryClient } from "@/lib/api/query-client"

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

/**
 * Tab content is not routed: the tab store owns what shows where, and UrlSync
 * keeps the URL in step with the focused editor group. The router only guards
 * auth and hosts the login page.
 */
function RootLayout() {
  const { mode } = useAuth()
  const { pathname, search } = useLocation()

  if (mode === "loading") return <Splash />
  if (mode === "error") return <Unreachable />
  if (mode === "anonymous") {
    return <Navigate to={`/login?next=${encodeURIComponent(pathname + search)}`} replace />
  }
  // An unapproved account can read nothing, so one screen beats a workbench of 403s.
  if (mode === "pending") return <PendingApproval />

  return (
    <>
      <Workbench />
      <CommandPalette />
    </>
  )
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <TooltipProvider delay={300}>
          <BrowserRouter>
            <Suspense fallback={<Splash />}>
              <Routes>
                <Route path="/login" element={<LoginPage />} />
                <Route path="*" element={<RootLayout />} />
              </Routes>
            </Suspense>
          </BrowserRouter>
          <Toaster position="bottom-right" />
        </TooltipProvider>
      </AuthProvider>
    </QueryClientProvider>
  )
}
