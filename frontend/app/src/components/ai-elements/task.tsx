import { ChevronDown, Search } from "lucide-react"
import type { ReactNode } from "react"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Spinner } from "@/components/ui/spinner"
import { cn } from "@/lib/utils"

type TaskStatus = "running" | "done" | "incomplete"

interface TaskProps {
  title: string
  status: TaskStatus
  defaultOpen?: boolean
  /** Controlled open state; leave both unset to let the trigger alone fold it. */
  open?: boolean
  onOpenChange?: (open: boolean) => void
  className?: string
  children: ReactNode
}

/**
 * A titled, foldable step list. Ported from Vercel AI Elements onto Base UI,
 * with `data-panel-open` in place of Radix `data-state`.
 */
function Task({ title, status, defaultOpen = false, open, onOpenChange, className, children }: TaskProps) {
  return (
    <Collapsible
      data-slot="ai-task"
      defaultOpen={defaultOpen}
      open={open}
      onOpenChange={onOpenChange}
      className={cn("w-full", className)}
    >
      <CollapsibleTrigger className="group/task flex w-full items-center gap-2 py-0.5 text-xs text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset">
        {status === "running" ? (
          <Spinner className="size-3.5 [&_svg]:size-3.5" />
        ) : (
          <Search className="size-3.5 shrink-0" />
        )}
        <span>{title}</span>
        <ChevronDown className="size-3.5 shrink-0 transition-transform group-data-[panel-open]/task:rotate-180" />
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-0.5 py-1 pl-1">{children}</CollapsibleContent>
    </Collapsible>
  )
}

/** One step in a Task. Wraps whatever the caller renders for a single item. */
function TaskItem({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <div data-slot="ai-task-item" className={cn("w-full text-xs text-muted-foreground", className)}>
      {children}
    </div>
  )
}

export { Task, TaskItem }
export type { TaskStatus }
