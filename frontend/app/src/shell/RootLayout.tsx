import { Navigate, useLocation } from "react-router"
import { CloudOff } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { useAuth } from "@/stores/auth"
import { AppShell } from "./AppShell"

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
export function RootLayout() {
  const { mode, setupRequired } = useAuth()
  const { pathname, search } = useLocation()

  if (mode === "loading") return <Spinner />
  if (mode === "error") return <Unreachable />
  // No admin exists yet, so nothing in the shell is reachable before setup.
  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "anonymous") {
    return <Navigate to={`/login?next=${encodeURIComponent(pathname + search)}`} replace />
  }

  return <AppShell />
}
