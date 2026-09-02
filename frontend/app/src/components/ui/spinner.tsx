import { Loader2 } from "lucide-react"
import { useEffect, useState } from "react"
import { cn } from "@/lib/utils"

/**
 * Centered loading spinner, used as the suspense/query fallback everywhere.
 * Its own render is deferred by `delay` ms so a query that resolves fast never
 * flashes a loader; pass `delay={0}` to show it right away.
 */
function Spinner({ className, delay = 150 }: { className?: string; delay?: number }) {
  const [shown, setShown] = useState(delay === 0)

  useEffect(() => {
    if (delay === 0) return
    const timer = setTimeout(() => setShown(true), delay)
    return () => clearTimeout(timer)
  }, [delay])

  if (!shown) return null

  return (
    <div className={cn("flex h-full items-center justify-center", className)}>
      <Loader2 className="size-5 animate-spin text-muted-foreground" />
    </div>
  )
}

export { Spinner }
