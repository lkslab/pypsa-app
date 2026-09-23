/**
 * The dockable runs pane. A tab strip of the project's live and recently
 * finished runs, and the active tab's status line, progress and log tail.
 * EditorColumn mounts it and owns the ephemeral maximize state, since
 * maximizing decides whether the editor above the pane renders at all.
 */
import { Maximize2, Minimize2, X } from "lucide-react"
import { useNavigate } from "react-router"
import { IconButton } from "@/components/icon-button"
import { RunStatusDot } from "@/components/run-status"
import { Button } from "@/components/ui/button"
import { Progress } from "@/components/ui/progress"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import type { RunSummary } from "@/lib/api/client"
import { isTerminalRun, useProjectRuns, useRun } from "@/lib/api/queries"
import { formatDuration, percentOf } from "@/lib/format"
import { KEYS } from "@/lib/keys"
import { runPath } from "@/lib/open"
import { runLabel } from "@/lib/run-label"
import { canEdit } from "@/lib/roles"
import { RUN_STATUS_LABEL } from "@/lib/run-status"
import { useTick } from "@/lib/use-tick"
import { showDialog } from "@/stores/dialogs"
import { useWorkspaceLayout, type PaneRuns } from "@/stores/workspace-layout"
import { LogViewer } from "./detail/LogViewer"
import { paneTabs } from "./pane-model"

const EMPTY_PANE: PaneRuns = { active: null, opened: [], dismissed: [] }

/** The fields a tab, its close button and its body need, from either the polled list or a direct fetch. */
type TabRun = Pick<
  RunSummary,
  | "id"
  | "status"
  | "configfile"
  | "workflow"
  | "jobs_finished"
  | "total_job_count"
  | "started_at"
  | "completed_at"
  | "effective_role"
>

/**
 * One tab. `run` comes from the polled project list when available. An id the
 * list no longer carries (opened a while ago, since scrolled off the page)
 * resolves itself with its own fetch instead of showing blank. An id that no
 * longer resolves at all (the run was deleted) renders as a closable Unknown
 * run tab rather than a permanent, nameless, uncloseable one.
 */
function PaneTab({ id, run, onClose }: { id: string; run: TabRun | undefined; onClose: () => void }) {
  const fallback = useRun(run ? undefined : id)
  const r = run ?? fallback.data
  if (!r) {
    if (fallback.isError) {
      return (
        <div className="relative flex items-center">
          <TabsTrigger value={id} title="Unknown run" className="pr-6">
            <span className="max-w-32 truncate text-muted-foreground">Unknown run</span>
          </TabsTrigger>
          <IconButton
            label="Close unknown run"
            size="icon-sm"
            className="absolute right-0.5 size-5"
            onClick={(e) => {
              e.stopPropagation()
              onClose()
            }}
          >
            <X className="size-3" />
          </IconButton>
        </div>
      )
    }
    return <TabsTrigger value={id} disabled aria-label="Loading run" />
  }

  const terminal = isTerminalRun(r.status)
  const label = runLabel(r.configfile, r.workflow)
  return (
    <div className="relative flex items-center">
      <TabsTrigger value={id} title={label} className={terminal ? "pr-6" : undefined}>
        <RunStatusDot status={r.status} />
        <span className="max-w-32 truncate">{label}</span>
      </TabsTrigger>
      {terminal && (
        <IconButton
          label={`Close ${label}`}
          size="icon-sm"
          className="absolute right-0.5 size-5"
          onClick={(e) => {
            e.stopPropagation()
            onClose()
          }}
        >
          <X className="size-3" />
        </IconButton>
      )}
    </div>
  )
}

/** The active tab's status line, progress bar, cancel control and log tail. */
function PaneBody({ run }: { run: TabRun }) {
  const terminal = isTerminalRun(run.status)
  useTick(!terminal)
  const writable = canEdit(run.effective_role)
  const elapsed = run.started_at ? formatDuration(run.started_at, terminal ? run.completed_at : undefined) : "–"
  const hasTotal = run.total_job_count !== null && run.total_job_count !== undefined

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex shrink-0 flex-col gap-1.5 border-b px-3 py-2">
        <div data-testid="pane-status" className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-muted-foreground">
          <span>{RUN_STATUS_LABEL[run.status]}</span>
          <span>·</span>
          <span>{elapsed}</span>
          {hasTotal && (
            <>
              <span>·</span>
              <span>
                {run.jobs_finished ?? 0} of {run.total_job_count} jobs
              </span>
            </>
          )}
          {writable && !terminal && (
            <Button
              variant="outline"
              size="sm"
              className="ml-auto h-6 text-xs"
              onClick={() =>
                showDialog({ kind: "cancelRun", id: run.id, label: runLabel(run.configfile, run.workflow) })
              }
            >
              Cancel
            </Button>
          )}
        </div>
        {hasTotal && (
          <Progress value={percentOf(run.jobs_finished, run.total_job_count as number)} className="h-1 w-full" />
        )}
      </div>
      <div className="min-h-0 flex-1">
        <LogViewer runId={run.id} compact />
      </div>
    </div>
  )
}

export function RunsPane({
  projectId,
  maximized = false,
  onToggleMaximize,
}: {
  projectId: string
  /** Ephemeral, owned by EditorColumn. Whether the pane fills the column alone. */
  maximized?: boolean
  onToggleMaximize?: () => void
}) {
  const navigate = useNavigate()
  const state = useWorkspaceLayout((s) => s.paneRuns[projectId] ?? EMPTY_PANE)
  const closePaneRun = useWorkspaceLayout((s) => s.closePaneRun)
  const setPaneActive = useWorkspaceLayout((s) => s.setPaneActive)

  const { data } = useProjectRuns(projectId)
  const runs = data?.data ?? []
  const byId = new Map(runs.map((r) => [r.id, r]))
  const tabs = paneTabs(runs, state)
  const activeId = state.active && tabs.includes(state.active) ? state.active : (tabs[0] ?? null)
  const activeFromList = activeId ? byId.get(activeId) : undefined
  const fallbackActive = useRun(activeId && !activeFromList ? activeId : undefined)
  const active = activeFromList ?? fallbackActive.data
  const activeUnresolvable = !!activeId && !activeFromList && fallbackActive.isError

  return (
    <div className="flex h-full min-h-0 flex-col bg-editor">
      <Tabs
        value={activeId ?? undefined}
        onValueChange={(next) => {
          if (typeof next === "string") setPaneActive(projectId, next)
        }}
        className="flex min-h-0 flex-1 flex-col gap-0"
      >
        <div className="flex shrink-0 items-center gap-2 border-b px-2 py-1">
          <span className="pl-1 text-xs font-medium text-muted-foreground">Runs</span>
          <TabsList variant="line" className="min-w-0 flex-1 flex-nowrap justify-start overflow-x-auto">
            {tabs.map((id) => (
              <PaneTab key={id} id={id} run={byId.get(id)} onClose={() => closePaneRun(projectId, id)} />
            ))}
          </TabsList>
          <div className="ml-auto flex shrink-0 items-center gap-1">
            {activeId && (
              <Button variant="ghost" size="sm" onClick={() => navigate(runPath(projectId, activeId))}>
                Open run page
              </Button>
            )}
            <IconButton label={maximized ? "Restore" : "Maximize"} onClick={() => onToggleMaximize?.()}>
              {maximized ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
            </IconButton>
            <IconButton
              label="Close pane"
              shortcut={KEYS.runs}
              onClick={() => useWorkspaceLayout.getState().toggle("runs")}
            >
              <X className="size-4" />
            </IconButton>
          </div>
        </div>
        {tabs.length === 0 ? (
          <div className="flex flex-1 items-center justify-center text-sm text-muted-foreground">No runs yet</div>
        ) : activeUnresolvable ? (
          <div className="flex flex-1 items-center justify-center text-sm text-muted-foreground">
            This run could not be loaded
          </div>
        ) : (
          active && <PaneBody run={active} />
        )}
      </Tabs>
    </div>
  )
}
