import { useRef } from "react"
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
import { useAuth, useIsOwner, useMayWrite } from "@/stores/auth"
import { useDocumentTitle } from "@/lib/document-title"
import { isTerminalRun, useRun, useSetRunVisibility } from "@/lib/api/queries"
import { Link, useNavigate, useParams, useSearchParams } from "react-router"
import { useUrlField } from "@/stores/use-url-field"
import { humanize } from "@/lib/format"
import { DateTime } from "@/components/date-time"
import { DetailSkeleton } from "@/components/skeletons"
import { useBreadcrumb } from "@/stores/breadcrumb"
import { showDialog } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { AssignProjectItems, useProjectLookup, reachLabel } from "@/features/projects"
import { RunStatusBadge } from "@/components/run-status"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { LogViewer } from "./detail/LogViewer"
import { OutputsTab } from "./detail/OutputsTab"
import { ConfigTab } from "./detail/ConfigTab"
import { OverviewTab } from "./detail/OverviewTab"
import { DurationChip, VisibilityIcon } from "./detail/chips"

const SECTIONS: SectionDef[] = [
  { id: "overview", label: "Overview" },
  { id: "jobs", label: "Jobs" },
  { id: "logs", label: "Logs" },
  { id: "outputs", label: "Outputs" },
  { id: "config", label: "Config" },
]
const SECTION_IDS = new Set(SECTIONS.map((s) => s.id))

export default function RunDetailPage() {
  const { runId: id } = useParams()
  const { runsEnabled, mode, deploymentMode } = useAuth()
  const mayWrite = useMayWrite()
  const isOwner = useIsOwner()
  // Hooks run before the guards below, so the id is withheld rather than the
  // call skipped: a server with runs off has nothing to answer with.
  const { data: run, error, refetch } = useRun(runsEnabled ? id : undefined)
  const setVisibility = useSetRunVisibility()
  const projects = useProjectLookup()
  const navigate = useNavigate()
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const showPanel = useWorkspaceLayout((s) => s.show)
  // The section rides the URL, so a logs link and an outputs link are different
  // addresses. Switching refines the same place, so it replaces rather than pushes.
  // A live run lands on Logs and a finished one on Overview, but the fallback is
  // locked to the first resolved status so a later flip does not yank the viewer
  // off the section they are reading. An explicit ?section= always wins.
  const initialSection = useRef<string | null>(null)
  if (run && !initialSection.current)
    initialSection.current = isTerminalRun(run.status) ? "overview" : "logs"
  const defaultSection = initialSection.current ?? "logs"
  const [rawSection, setSection] = useUrlField("section", defaultSection)
  // A stale deep link (e.g. `?section=workflow` from the retired Workflow
  // tab) must land on the default section instead of matching no tab and
  // rendering a blank body.
  const section = SECTION_IDS.has(rawSection) ? rawSection : defaultSection
  // The job a viewer asked to see, e.g. from the failure banner's "Show job".
  // Rides its own URL field so it survives a refresh alongside the section.
  const [job] = useUrlField("job", "")
  // Two sequential useUrlField setters would each compute their patch off the
  // same pre-click search params and the second would clobber the first, so
  // this jumps both fields in one navigation instead.
  const [, setSearchParams] = useSearchParams()
  const onShowJob = (snakemakeJobId: number) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.set("job", String(snakemakeJobId))
        next.set("section", "jobs")
        return next
      },
      { replace: true },
    )
  }

  // The workflow names the run in the header crumb and the tab title, nothing
  // while it loads.
  useBreadcrumb(run ? [{ label: run.workflow }] : [])
  useDocumentTitle(run?.workflow)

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
  if (!id) return null

  // A page pointing at a run that is gone (deleted elsewhere, stale deep link).
  // Without this the header sits on its spinner forever. Only fires when nothing
  // ever loaded, since a failed poll of a run already on screen is not gone.
  if (error && !run) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
        <div>
          <Button variant="outline" size="sm" render={<Link to="/runs" />}>
            Back to runs
          </Button>
        </div>
      </div>
    )
  }

  // Error and off-server cases handled above, so a missing run here is the
  // initial load. Hold the layout with a skeleton rather than a bare spinner.
  if (!run) return <DetailSkeleton />

  const project = run.project_id ? projects.get(run.project_id) : undefined
  const terminal = isTerminalRun(run.status)
  const label = run.workflow
  const writable = mayWrite(run.owner.username)

  // Reopen the chat that dispatched this run on the session that owns it. Needs a
  // project, since the chat panel only exists inside a project workspace.
  const openDispatchingChat = () => {
    if (!run?.agent_session_id || !run.project_id) return
    setActiveSession(run.project_id, run.agent_session_id)
    showPanel("chat")
    navigate(`/projects/${run.project_id}`)
  }

  // Taking access away needs no confirm; handing it out does.
  const toggleVisibility = () => {
    if (!run) return
    if (run.visibility === "public") setVisibility.mutate({ id, visibility: "private" })
    else showDialog({ kind: "publishRun", id, label: run.workflow })
  }

  return (
    <div className="flex h-full flex-col">
      <IdentityBar
        actions={
          <>
            {/* Attached, the project decides the reach, so there is nothing to
                set here. Local mode has no visibility concept at all. */}
            {deploymentMode !== "local" &&
              (project ? (
                /* Below md the h-9 bar cannot fit wrapped text, so the label hides. */
                <span className="hidden shrink-0 items-center gap-1 whitespace-nowrap px-2 text-xs text-muted-foreground md:flex">
                  <VisibilityIcon visibility={run.effective_visibility} className="size-3.5" />
                  {reachLabel(run.effective_visibility, project.name)}
                </span>
              ) : writable ? (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={toggleVisibility}
                  className="hidden md:inline-flex"
                >
                  <VisibilityIcon visibility={run.visibility} className="size-4" />
                  {humanize(run.visibility)}
                </Button>
              ) : (
                <span className="hidden shrink-0 items-center gap-1 whitespace-nowrap px-2 text-xs text-muted-foreground md:flex">
                  <VisibilityIcon visibility={run.visibility} className="size-3.5" />
                  {humanize(run.visibility)}
                </span>
              ))}
            {writable && !terminal && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => showDialog({ kind: "cancelRun", id, label })}
              >
                <Ban className="size-4" />
                <span className="hidden md:inline">Cancel</span>
              </Button>
            )}
            {/* Filing under a project (the owner's alone) and deleting live behind
                the overflow menu, pinned last. */}
            {(writable || isOwner(run.owner.username)) && (
              <DropdownMenu>
                <DropdownMenuTrigger render={<IconButton label="More actions" />}>
                  <MoreHorizontal className="size-4" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  {isOwner(run.owner.username) && (
                    <AssignProjectItems
                      kind="run"
                      objectId={id}
                      projectId={run.project_id}
                      effectiveVisibility={run.effective_visibility}
                    />
                  )}
                  {isOwner(run.owner.username) && writable && <DropdownMenuSeparator />}
                  {writable && (
                    <DropdownMenuItem
                      variant="destructive"
                      onClick={() => showDialog({ kind: "deleteRun", id, label })}
                    >
                      <Trash2 className="size-4" />
                      Delete
                    </DropdownMenuItem>
                  )}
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
            <Badge variant="outline" className="shrink-0 whitespace-nowrap text-destructive">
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
              variant="outline"
              className="border-warning/40 text-warning"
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
              {run.git_sha?.slice(0, 8) ?? run.git_ref ?? "default"}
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
          {run.agent_session_id && run.project_id && (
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
        {section === "jobs" && (
          <div className="p-4 text-sm text-muted-foreground">
            {job ? `Job ${job}` : "Select a job to inspect."}
          </div>
        )}
        {section === "logs" && <LogViewer runId={id} />}
        {section === "outputs" && (
          <OutputsTab
            projectId={run.project_id ?? undefined}
            runId={id}
            networks={run.networks}
            live={!terminal}
          />
        )}
        {section === "config" && <ConfigTab runId={id} />}
      </div>
    </div>
  )
}
