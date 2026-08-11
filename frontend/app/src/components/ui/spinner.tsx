import { Loader2 } from "lucide-react"
import { cn } from "@/lib/utils"

/** Centered loading spinner, used as the suspense/query fallback everywhere. */
function Spinner({ className }: { className?: string }) {
  return (
    <div className={cn("flex h-full items-center justify-center", className)}>
      <Loader2 className="size-5 animate-spin text-muted-foreground" />
    </div>
  )
}

export { Spinner }
