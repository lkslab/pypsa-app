import { useEffect, useRef } from "react"
import { useNavigate } from "react-router"
import {
  Ban,
  Calendar,
  FileText,
  GitBranch,
  MessageSquare,
  MoreHorizontal,
  Server,
  Trash2,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ErrorState } from "@/components/list-rows"
import { IconButton } from "@/components/icon-button"
import { IdentityBar } from "@/components/shell/IdentityBar"
import { SectionTabs, type SectionDef } from "@/components/shell/SectionTabs"
import { useAuth } from "@/stores/auth"
import { isTerminalRun, useProject, useRun } from "@/lib/api/queries"
import { DateTime } from "@/components/date-time"
import { DetailSkeleton } from "@/components/skeletons"
import { showDialog } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { canEdit, ROLE_LABEL } from "@/lib/roles"
import { RunStatusBadge } from "@/components/run-status"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { runPath } from "@/lib/open"
import { runIdOf, closeDeletedTab, useTabStore } from "@/stores/tabs"
import { useTabEntry, useTabField } from "@/stores/tab-context"
import { LogViewer } from "./detail/LogViewer"
import { OutputsTab } from "./detail/OutputsTab"
import { ConfigTab } from "./detail/ConfigTab"
import { OverviewTab } from "./detail/OverviewTab"
import { JobsTab } from "./detail/JobsTab"
import { DurationChip } from "./detail/chips"

const SECTIONS: SectionDef[] = [
  { id: "overview", label: "Overview" },
  { id: "jobs", label: "Jobs" },
  { id: "logs", label: "Logs" },
  { id: "outputs", label: "Outputs" },
  { id: "config", label: "Config" },
]
const SECTION_IDS = new Set(SECTIONS.map((s) => s.id))

/** A run's tab, for watching it next to its project's other artifacts. */
export default function RunPage() {
  const navigate = useNavigate()
  const { entry, setState } = useTabEntry()
  const runId = runIdOf(entry.desc)!
  const projectId = useTabStore((s) => s.activeProjectId)
  const { runsEnabled, mode, deploymentMode } = useAuth()
  // Hooks run before the guards below, so the id is withheld rather than the
  // call skipped: a server with runs off has nothing to answer with.
  const { data: run, error, refetch } = useRun(runsEnabled ? runId : undefined)
  // For the role line, which names the project the role comes from.
  const { data: project } = useProject(projectId ?? undefined)
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const showPanel = useWorkspaceLayout((s) => s.show)
  // The section and job live in the tab's addressable state. A live run lands
  // on Logs and a finished one on Overview, but the fallback is locked to the
  // first resolved status so a later flip does not yank the viewer off the
  // section they are reading. Neither is a history entry.
  const initialSection = useRef<string | null>(null)
  if (run && !initialSection.current)
    initialSection.current = isTerminalRun(run.status) ? "overview" : "logs"
  const defaultSection = initialSection.current ?? "logs"
  const [rawSection, setSection] = useTabField("section", defaultSection)
  // A stale section (e.g. from the retired Workflow tab) must land on the
  // default section instead of matching no tab and rendering a blank body.
  const section = SECTION_IDS.has(rawSection) ? rawSection : defaultSection
  // The job a viewer asked to see, e.g. from the failure banner's "Show job".
  const [job, setJob] = useTabField("job", "")
  const onShowJob = (snakemakeJobId: number) => setState({ job: String(snakemakeJobId), section: "jobs" })

  // A run addressed under the wrong project (a stale link, a moved run) settles
  // on its own project's address, the same redirect UrlSync does for a tab
  // whose artifact home is not this route's project.
  useEffect(() => {
    if (run && run.project_id !== projectId) {
      navigate(runPath(run.project_id, runId, { section, job }), { replace: true })
    }
  }, [run, projectId, runId, section, job, navigate])

  if (mode === "loading") return null
  if (!runsEnabled)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyTitle>Runs unavailable</EmptyTitle>
          <EmptyDescription>Runs are not enabled on this server.</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  // A tab pointing at a run that is gone (deleted elsewhere, a bad link). Only
  // fires when nothing ever loaded, since a failed poll of a run already on
  // screen is not gone.
  if (error && !run) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
        <div>
          <Button variant="outline" size="sm" onClick={() => closeDeletedTab({ kind: "run", runId })}>
            Close tab
          </Button>
        </div>
      </div>
    )
  }

  // Error and off-server cases handled above, so a missing run here is the
  // initial load, or a redirect to the run's own project waiting to land.
  if (!run || run.project_id !== projectId) return <DetailSkeleton />

  const terminal = isTerminalRun(run.status)
  const label = run.workflow
  const writable = canEdit(run.effective_role)

  // Reopen the chat that dispatched this run on the session that owns it. The
  // tab already sits in the run's project, so there is nowhere to navigate.
  const openDispatchingChat = () => {
    if (!run.agent_session_id) return
    setActiveSession(run.project_id, run.agent_session_id)
    showPanel("chat")
  }

  return (
    <div className="flex h-full flex-col">
      <IdentityBar
        actions={
          <>
            {/* The project decides the role, so there is nothing to set here.
                Local mode has no role concept at all. */}
            {deploymentMode !== "local" && project && (
              /* Below md the h-9 bar cannot fit wrapped text, so the label hides. */
              <span className="hidden shrink-0 items-center gap-1 whitespace-nowrap px-2 text-xs text-muted-foreground md:flex">
                {ROLE_LABEL[run.effective_role]} via {project.name}
              </span>
            )}
            {writable && !terminal && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => showDialog({ kind: "cancelRun", id: runId, label })}
              >
                <Ban className="size-4" />
                <span className="hidden md:inline">Cancel</span>
              </Button>
            )}
            {/* Deleting lives behind the overflow menu, pinned last. */}
            {writable && (
              <DropdownMenu>
                <DropdownMenuTrigger render={<IconButton label="More actions" />}>
                  <MoreHorizontal className="size-4" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem
                    variant="destructive"
                    onClick={() => showDialog({ kind: "deleteRun", id: runId, label })}
                  >
                    <Trash2 className="size-4" />
                    Delete
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </>
        }
      >
        <div className="flex min-w-0 items-center gap-2 overflow-hidden">
          <span className="min-w-24 truncate text-sm font-medium">{run.workflow}</span>
          <span title={run.status_reason ?? undefined}>
            <RunStatusBadge status={run.status} />
          </span>
          {typeof run.exit_code === "number" && run.exit_code !== 0 && (
            <Badge variant="destructive" className="shrink-0 whitespace-nowrap">
              exit {run.exit_code}
            </Badge>
          )}
          {run.kind === "baseline" && (
            <Badge variant="outline" className="shrink-0 whitespace-nowrap">
              Baseline
            </Badge>
          )}
          {run.kind === "bundle" && (
            <Badge variant="outline" className="shrink-0 whitespace-nowrap">
              Bundle
            </Badge>
          )}
          {run.git_dirty && (
            <Badge
              variant="warning"
              title="this run executed against a modified tree"
            >
              edited inputs
            </Badge>
          )}
          {/* Status stays in the bar so it reads on every section. Below md this
              secondary metadata hides rather than wrapping to a second line. */}
          <div className="hidden items-center gap-1.5 whitespace-nowrap text-xs text-muted-foreground md:flex">
            <span className="flex items-center gap-1">
              <GitBranch className="size-3.5" />
              {run.git_sha?.slice(0, 8) ?? "default"}
            </span>
            {run.started_at && (
              <>
                <span>·</span>
                <DurationChip
                  startedAt={run.started_at}
                  completedAt={run.completed_at}
                  terminal={terminal}
                />
              </>
            )}
            <span>·</span>
            <span className="flex items-center gap-1">
              <Calendar className="size-3.5" />
              <DateTime value={run.created_at} variant="absolute" />
            </span>
            <span>·</span>
            <span className="flex items-center gap-1">
              <Server className="size-3.5" />
              {run.backend.name}
            </span>
            {run.configfile && (
              <>
                <span>·</span>
                <span className="flex items-center gap-1">
                  <FileText className="size-3.5" />
                  {run.configfile}
                </span>
              </>
            )}
          </div>
          {run.agent_session_id && (
            <button
              type="button"
              onClick={openDispatchingChat}
              className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
            >
              <MessageSquare className="size-3.5" />
              Dispatched from chat
            </button>
          )}
        </div>
      </IdentityBar>

      <SectionTabs sections={SECTIONS} value={section} onChange={setSection} />

      <div className="min-h-0 flex-1 border-t">
        {section === "overview" && (
          <OverviewTab run={run} onOpenSection={setSection} onShowJob={onShowJob} />
        )}
        {section === "jobs" && <JobsTab run={run} selectedJob={job} onSelectJob={setJob} />}
        {section === "logs" && <LogViewer runId={runId} />}
        {section === "outputs" && (
          <OutputsTab
            projectId={run.project_id}
            runId={runId}
            networks={run.networks}
            live={!terminal}
            canPromote={writable}
          />
        )}
        {section === "config" && <ConfigTab runId={runId} projectId={run.project_id} />}
      </div>
    </div>
  )
}
