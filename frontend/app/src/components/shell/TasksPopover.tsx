/**
 * Background tasks, one click away from anywhere. Controlled through the shell
 * store so starting a task can reveal it (revealTasks) without a click.
 */
import { lazy, Suspense, useEffect, useRef } from "react"
import { ListChecks } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Spinner } from "@/components/ui/spinner"
import { revealTasks, useShellStore } from "@/stores/shell"
import { useActiveTaskCount } from "@/stores/tasks"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"

const TasksTool = lazy(() => import("@/features/tasks/TasksTool"))
const ClearFinishedTasks = lazy(() =>
  import("@/features/tasks/TasksTool").then((m) => ({ default: m.ClearFinishedTasks })),
)

/** Small count pill, inline beside the label when expanded, on the icon when collapsed. */
function CountBadge({ count, floating }: { count: number; floating: boolean }) {
  return (
    <Badge
      className={cn(
        "size-3.5 min-w-0 rounded-full px-0 text-[9px]",
        floating && "absolute -right-1.5 -top-1.5",
      )}
    >
      {count}
    </Badge>
  )
}

export function TasksPopover({ expanded }: { expanded: boolean }) {
  const open = useShellStore((s) => s.tasksOpen)
  const setOpen = useShellStore((s) => s.setTasksOpen)
  const activeTasks = useActiveTaskCount()

  // A task starting is exactly when you want to see Tasks. Only the first one:
  // reopening a popover the user closed because another task in the batch
  // happened to start is not a reveal they asked for.
  const hadTasks = useRef(false)
  useEffect(() => {
    if (activeTasks > 0 && !hadTasks.current) revealTasks()
    hadTasks.current = activeTasks > 0
  }, [activeTasks])

  const trigger = (
    <PopoverTrigger
      render={
        <button
          aria-label="Tasks"
          title="Tasks"
          className={cn(
            "flex h-8 w-full items-center rounded-sm text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
            expanded ? "gap-2 px-2" : "justify-center",
          )}
        />
      }
    >
      <span className="relative flex shrink-0">
        <ListChecks className="size-4" />
        {activeTasks > 0 && !expanded && <CountBadge count={activeTasks} floating />}
      </span>
      {expanded && (
        <>
          <span className="truncate text-sm">Tasks</span>
          {activeTasks > 0 && <span className="ml-auto">
            <CountBadge count={activeTasks} floating={false} />
          </span>}
        </>
      )}
    </PopoverTrigger>
  )

  return (
    <Popover open={open} onOpenChange={setOpen}>
      {expanded ? (
        trigger
      ) : (
        <Tooltip>
          <TooltipTrigger render={<span />}>{trigger}</TooltipTrigger>
          <TooltipContent side="right">Tasks</TooltipContent>
        </Tooltip>
      )}
      <PopoverContent side="right" align="end" className="w-80 gap-0 p-0">
        <div className="flex h-8 items-center border-b px-3">
          <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Tasks</span>
          <span className="ml-auto">
            <Suspense fallback={null}>
              <ClearFinishedTasks />
            </Suspense>
          </span>
        </div>
        <div className="max-h-96 overflow-y-auto">
          <Suspense fallback={<Spinner />}>
            <TasksTool />
          </Suspense>
        </div>
      </PopoverContent>
    </Popover>
  )
}
