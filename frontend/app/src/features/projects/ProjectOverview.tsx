/**
 * The bare project route, and the target of the /overview workspace page,
 * what a project holds and the controls to grow it, one screen above the
 * workspace tabs. Reuses the sidebar's row vocabulary (`Row`, `EmptyList`)
 * for Networks/Runs/Reports rather than a table, since these are the same
 * three lists `SidebarExplorer` renders, just wider. A non-null `section`
 * scrolls that section into view.
 */
import { type ReactNode, useEffect, useRef, useState } from "react"
import { FileText, MessageSquare, Play, Plus, Upload } from "lucide-react"
import { toast } from "sonner"
import { EmptyList, ErrorState, Row } from "@/components/list-rows"
import { ListShell } from "@/components/list-page"
import { PypsaIcon } from "@/components/PypsaIcon"
import { RenameInput } from "@/components/rename-input"
import { RunStatusDot } from "@/components/run-status"
import { DetailSkeleton } from "@/components/skeletons"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { requestNewChat } from "@/features/assistant"
import { openRunInPane } from "@/features/runs"
import type { ProjectResponse, WorkflowStatusResponse } from "@/lib/api/client"
import {
  createProjectReport,
  useCloneWorkflow,
  useProject,
  useProjectContents,
  useProjectDiff,
  useUpdateProject,
  useWorkflowStatus,
} from "@/lib/api/queries"
import { formatRelative } from "@/lib/format"
import { useOpenInProject } from "@/lib/open"
import { runLabel } from "@/lib/run-label"
import { canEdit, canOwn, ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { showDialog } from "@/stores/dialogs"
import { openTab, tabKey, useVisibleTabKeys, type OverviewSection, type TabDescriptor } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

function Section({
  id,
  sectionRef,
  title,
  action,
  children,
}: {
  id: string
  sectionRef?: (el: HTMLDivElement | null) => void
  title: string
  action?: ReactNode
  children: ReactNode
}) {
  return (
    <div id={id} ref={sectionRef} className="flex flex-col gap-1">
      <div className="flex items-center justify-between">
        <h2 className="px-1 text-xs font-medium text-muted-foreground">{title}</h2>
        {action}
      </div>
      <div className="flex flex-col">{children}</div>
    </div>
  )
}

/**
 * The Workflow row's absent/failed state. A viewer just reads "No workflow
 * yet.", an editor gets the manual clone form (a failed attempt shows its
 * error above the form and relabels the button Retry). The assistant's
 * `clone_workflow` tool is the other entry point, so the form never offers
 * the app's default workflow, only an explicit URL.
 *
 * `cloneWorkflow` is created by the parent and passed in rather than owned
 * here: a `cloning` status renders a different branch of the Workflow row
 * entirely (see below), so this component unmounts and remounts when a
 * clone lands on `failed`. Owning the mutation locally would lose its
 * `variables` on that remount, blanking the URL field and leaving Retry
 * disabled; a parent that survives the remount keeps them.
 */
function WorkflowEmptyState({
  status,
  canEdit,
  cloneWorkflow,
}: {
  status: WorkflowStatusResponse
  canEdit: boolean
  cloneWorkflow: ReturnType<typeof useCloneWorkflow>
}) {
  const [url, setUrl] = useState(
    () => cloneWorkflow.variables?.workflow || status.workflow_url || "",
  )
  const [ref, setRef] = useState(() => cloneWorkflow.variables?.ref ?? "")

  if (!canEdit) {
    return <span className="text-muted-foreground">No workflow yet.</span>
  }

  const trimmedUrl = url.trim()
  const disabled = !trimmedUrl || cloneWorkflow.isPending
  const failed = status.status === "failed"

  return (
    <div className="flex flex-col gap-2">
      {failed && status.error && <p className="text-sm text-destructive">{status.error}</p>}
      <p className="text-sm text-muted-foreground">
        No workflow yet. Ask the assistant, or clone a repository.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          aria-label="Workflow git URL"
          placeholder="https://github.com/org/repo"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          className="h-7 w-64 max-w-full"
        />
        <Input
          aria-label="Workflow ref, optional"
          placeholder="main"
          value={ref}
          onChange={(e) => setRef(e.target.value)}
          className="h-7 w-48 max-w-full"
        />
        <Button
          size="sm"
          disabled={disabled}
          onClick={() => cloneWorkflow.mutate({ workflow: trimmedUrl, ref: ref.trim() || undefined })}
        >
          {failed ? "Retry" : "Clone"}
        </Button>
      </div>
    </div>
  )
}

/**
 * The overview's title. An owner of a non-personal project can click it to
 * rename in place. A personal project explains why it can't be renamed, and
 * a non-owner just reads it.
 */
function ProjectTitle({ project }: { project: ProjectResponse }) {
  const [renaming, setRenaming] = useState(false)
  const update = useUpdateProject(project.id)

  if (renaming) {
    return (
      <RenameInput
        initial={project.name}
        label="Project name"
        className="text-2xl font-semibold tracking-tight"
        onDone={(value) => {
          setRenaming(false)
          const name = value?.trim()
          if (name && name !== project.name) update.mutate({ name })
        }}
      />
    )
  }

  if (canOwn(project.effective_role) && !project.is_personal) {
    return (
      <button
        type="button"
        onClick={() => setRenaming(true)}
        aria-label={`Rename project ${project.name}`}
        className="rounded-sm px-1 -mx-1 outline-hidden hover:bg-accent focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        {project.name}
      </button>
    )
  }

  if (project.is_personal) {
    return (
      <Tooltip>
        <TooltipTrigger render={<span />}>{project.name}</TooltipTrigger>
        <TooltipContent>A personal project is always named "Personal" and cannot be renamed</TooltipContent>
      </Tooltip>
    )
  }

  return <>{project.name}</>
}

export default function ProjectOverview({
  projectId,
  section,
}: {
  projectId: string
  section?: OverviewSection | null
}) {
  const {
    data: project,
    isLoading: projectLoading,
    error: projectError,
    refetch: refetchProject,
  } = useProject(projectId)
  const {
    data: contents,
    isLoading: contentsLoading,
    error: contentsError,
    refetch: refetchContents,
  } = useProjectContents(projectId)
  const diff = useProjectDiff(projectId)
  const {
    data: workflowStatus,
    isLoading: workflowStatusLoading,
    refetch: refetchWorkflowStatus,
  } = useWorkflowStatus(projectId)
  const cloneWorkflow = useCloneWorkflow(projectId)
  const open = useOpenInProject(projectId)
  const visible = useVisibleTabKeys()
  const runsOpen = useWorkspaceLayout((s) => s.runs)
  const activePaneRun = useWorkspaceLayout((s) => s.paneRuns[projectId]?.active)
  const { deploymentMode } = useAuth()
  const sectionEls = useRef<Partial<Record<OverviewSection, HTMLDivElement | null>>>({})

  // Scrolls the addressed section into view on mount and whenever it changes.
  // Also re-runs once loading settles, since the sections (and their refs)
  // only exist in the DOM once the content they hold has arrived.
  useEffect(() => {
    if (!section) return
    sectionEls.current[section]?.scrollIntoView()
  }, [section, projectLoading, contentsLoading, workflowStatusLoading])

  if (projectError || contentsError) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState
          error={projectError ?? contentsError}
          onRetry={() => {
            void refetchProject()
            void refetchContents()
          }}
          className="rounded-lg border p-6"
        />
      </div>
    )
  }

  // The workflow status query settling with no data (a failed fetch) is not
  // an overview-blocking error the way project/contents are. The rest of the
  // page (networks, runs, reports) still renders, and the Workflow row below
  // falls back to its own inline retry instead of a full-page ErrorState.
  if (projectLoading || contentsLoading || workflowStatusLoading || !project) {
    return <DetailSkeleton />
  }

  const editable = canEdit(project.effective_role)
  const networks = contents?.networks ?? []
  const runs = contents?.runs ?? []
  const reports = contents?.reports ?? []
  const fileCount = diff.data?.files.length ?? 0

  return (
    <ListShell
      title={<ProjectTitle project={project} />}
      description={project.description ?? undefined}
      actions={
        editable && (
          <>
            <Button variant="outline" onClick={() => showDialog({ kind: "uploadNetwork", projectId })}>
              <Upload className="size-4" />
              Import network
            </Button>
            <Button variant="outline" onClick={() => requestNewChat(projectId)}>
              <MessageSquare className="size-4" />
              Start chat
            </Button>
            <Button
              onClick={() => toast("Not implemented yet. Ask the assistant to launch a run.")}
            >
              <Play className="size-4" />
              Launch run
            </Button>
          </>
        )
      }
    >
      <dl className="grid grid-cols-fields gap-x-6 gap-y-1.5 text-sm">
        <dt className="text-muted-foreground">Workflow</dt>
        <dd>
          {!workflowStatus ? (
            <span className="flex flex-wrap items-center gap-2 text-destructive">
              <span>Could not load workflow status.</span>
              <Button variant="ghost" size="sm" onClick={() => void refetchWorkflowStatus()}>
                Try again
              </Button>
            </span>
          ) : workflowStatus.status === "ready" ? (
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span>{workflowStatus.workflow_url}</span>
              {workflowStatus.branch && (
                <span className="text-muted-foreground">{workflowStatus.branch}</span>
              )}
              {workflowStatus.workflow_sha && (
                <span className="text-muted-foreground">{workflowStatus.workflow_sha.slice(0, 8)}</span>
              )}
            </span>
          ) : workflowStatus.status === "cloning" ? (
            <span className="flex items-center gap-2 text-muted-foreground">
              <Spinner delay={0} className="h-auto p-0" />
              Cloning workflow
            </span>
          ) : (
            <WorkflowEmptyState status={workflowStatus} canEdit={editable} cloneWorkflow={cloneWorkflow} />
          )}
        </dd>
        {diff.data && (
          <>
            <dt className="text-muted-foreground">Changes</dt>
            <dd className="flex items-center gap-2">
              <span>
                {fileCount} file{fileCount === 1 ? "" : "s"} changed
              </span>
              <Button variant="ghost" size="sm" onClick={() => openTab({ kind: "changes" })}>
                Open changes
              </Button>
            </dd>
          </>
        )}
        {deploymentMode !== "local" && (
          <>
            <dt className="text-muted-foreground">Role</dt>
            <dd>{ROLE_LABEL[project.effective_role]}</dd>
          </>
        )}
      </dl>

      <div className="flex flex-col gap-6">
        <Section id="overview-networks" sectionRef={(el) => (sectionEls.current.networks = el)} title="Networks">
          {networks.length === 0 ? (
            <EmptyList>No networks yet</EmptyList>
          ) : (
            networks.map((n) => {
              const desc: TabDescriptor = { kind: "network", networkId: n.id }
              const key = tabKey(desc)
              const label = n.name ?? n.id
              return (
                <Row
                  key={key}
                  active={visible.has(key)}
                  onClick={() => open(desc)}
                  icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
                  label={label}
                  title={label}
                />
              )
            })
          )}
        </Section>

        <Section id="overview-runs" sectionRef={(el) => (sectionEls.current.runs = el)} title="Runs">
          {runs.length === 0 ? (
            <EmptyList>No runs yet</EmptyList>
          ) : (
            runs.map((run) => {
              const label = runLabel(run.configfile, run.workflow)
              return (
                <Row
                  key={run.id}
                  active={runsOpen && activePaneRun === run.id}
                  onClick={() => openRunInPane(projectId, run.id)}
                  icon={<RunStatusDot status={run.status} />}
                  label={label}
                  subtitle={formatRelative(run.created_at)}
                  title={label}
                />
              )
            })
          )}
        </Section>

        <Section
          id="overview-reports"
          sectionRef={(el) => (sectionEls.current.reports = el)}
          title="Reports"
          action={
            editable && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  void createProjectReport(projectId).then((report) => {
                    if (report) open({ kind: "report", reportId: report.id })
                  })
                }}
              >
                <Plus />
                Create report
              </Button>
            )
          }
        >
          {reports.length === 0 ? (
            <EmptyList>No reports yet</EmptyList>
          ) : (
            reports.map((r) => {
              const desc: TabDescriptor = { kind: "report", reportId: r.id }
              const key = tabKey(desc)
              return (
                <Row
                  key={key}
                  active={visible.has(key)}
                  onClick={() => open(desc)}
                  icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
                  label={r.name}
                  title={r.name}
                />
              )
            })
          )}
        </Section>
      </div>
    </ListShell>
  )
}
