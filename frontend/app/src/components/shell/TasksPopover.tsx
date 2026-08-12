/**
 * Background tasks, one click away from anywhere. Controlled through the shell
 * store so starting a task can reveal it (revealTasks) without a click.
 */
import { lazy, Suspense, useEffect, useRef } from "react"
import { ListChecks } from "lucide-react"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Spinner } from "@/components/ui/spinner"
import { revealTasks, useShellStore } from "@/stores/shell"
import { useActiveTaskCount } from "@/stores/tasks"
import { cn } from "@/lib/utils"

const TasksTool = lazy(() => import("@/features/tasks/TasksTool"))
const ClearFinishedTasks = lazy(() =>
  import("@/features/tasks/TasksTool").then((m) => ({ default: m.ClearFinishedTasks })),
)

export function TasksPopover({ collapsed }: { collapsed: boolean }) {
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

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger
        render={
          <button
            aria-label="Tasks"
            className={cn(
              "flex h-8 w-full items-center gap-2 rounded-sm px-2 text-[13px] text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
              collapsed && "justify-center px-0",
            )}
          />
        }
      >
        <span className="relative flex shrink-0">
          <ListChecks className="size-4" />
          {activeTasks > 0 && (
            <span className="absolute -right-1.5 -top-1.5 flex size-3.5 items-center justify-center rounded-full bg-primary text-[9px] font-medium text-primary-foreground">
              {activeTasks}
            </span>
          )}
        </span>
        {!collapsed && <span>Tasks</span>}
      </DropdownMenuTrigger>
      <DropdownMenuContent side="right" align="end" className="w-80 p-0">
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
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
