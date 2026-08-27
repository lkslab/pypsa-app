import type { ReactNode } from "react"
import { cn } from "@/lib/utils"

interface ShimmerProps {
  children: ReactNode
  className?: string
}

/** Text with a light sweeping across it, for a turn that has yet to say anything. */
function Shimmer({ children, className }: ShimmerProps) {
  return (
    <span
      data-slot="ai-shimmer"
      className={cn(
        "animate-text-shimmer bg-[length:200%_100%] bg-clip-text text-transparent",
        "bg-[linear-gradient(90deg,var(--muted-foreground)_40%,var(--foreground)_50%,var(--muted-foreground)_60%)]",
        className
      )}
    >
      {children}
    </span>
  )
}

export { Shimmer }
