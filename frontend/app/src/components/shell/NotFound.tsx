import { Link, useLocation } from "react-router"

/** A stale or mistyped link should say so rather than silently landing somewhere else. */
export function NotFound() {
  const { pathname } = useLocation()
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 p-8 text-center">
      <div>
        <p className="font-medium">Page not found</p>
        <p className="text-sm text-muted-foreground">
          Nothing matches <code className="font-mono">{pathname}</code>.
        </p>
      </div>
      <Link to="/networks" className="text-sm text-primary underline underline-offset-4">
        Go to networks
      </Link>
    </div>
  )
}
