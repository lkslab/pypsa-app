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
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { requestNewChat } from "@/features/assistant"
import { openRunInPane } from "@/features/runs"
import type { ProjectResponse, WorkflowCatalogEntryResponse } from "@/lib/api/client"
import {
  createProjectReport,
  useCreateWorkspace,
  useProject,
  useProjectContents,
  useProjectDiff,
  useUpdateProject,
  useWorkflowCatalog,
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

/** A trailing `.git` is cosmetic, two URLs differing only by it are the same repo. */
const stripDotGit = (url: string) => url.replace(/\.git$/, "")

function matchCatalogEntry(
  entries: WorkflowCatalogEntryResponse[],
  workflowUrl: string,
): WorkflowCatalogEntryResponse | undefined {
  const target = stripDotGit(workflowUrl)
  return entries.find((e) => stripDotGit(e.repo_url) === target)
}

const CUSTOM_URL = "__custom__"

/** The pin control for an unpinned, editable project's Workflow row. */
function WorkflowPinControl({
  projectId,
  entries,
  defaultWorkflow,
}: {
  projectId: string
  entries: WorkflowCatalogEntryResponse[]
  defaultWorkflow: string | undefined
}) {
  const createWorkspace = useCreateWorkspace(projectId)

  const [selected, setSelected] = useState<string>(CUSTOM_URL)
  const [url, setUrl] = useState("")
  // Guards the preselect effect so a later catalog refetch never overrides a
  // choice the user has already made.
  const preselected = useRef(false)

  // Preselect once the default arrives, the default model if it names a
  // catalog entry, otherwise Custom URL prefilled with it.
  useEffect(() => {
    if (preselected.current || defaultWorkflow === undefined) return
    preselected.current = true
    if (entries.some((e) => e.model === defaultWorkflow)) {
      setSelected(defaultWorkflow)
      return
    }
    // The default may itself be a raw URL that happens to name a catalog
    // entry (e.g. an instance default pointing at its repo_url); prefer the
    // catalog entry over a raw Custom URL prefill.
    const matched = matchCatalogEntry(entries, defaultWorkflow)
    if (matched) {
      setSelected(matched.model)
      return
    }
    setSelected(CUSTOM_URL)
    setUrl(defaultWorkflow)
  }, [defaultWorkflow, entries])

  const isCustom = selected === CUSTOM_URL
  const workflow = isCustom ? url.trim() : selected
  const canPin = !createWorkspace.isPending && !!workflow

  return (
    <div className="flex flex-wrap items-center gap-2">
      <Select value={selected} onValueChange={(v) => v && setSelected(v)}>
        <SelectTrigger aria-label="Workflow to pin" size="sm">
          <SelectValue>
            {(value: string) =>
              value === CUSTOM_URL
                ? "Custom URL"
                : (entries.find((e) => e.model === value)?.display_name ?? value)
            }
          </SelectValue>
        </SelectTrigger>
        <SelectContent>
          {entries.map((e) => (
            <SelectItem key={e.model} value={e.model}>
              {e.display_name}
            </SelectItem>
          ))}
          <SelectItem value={CUSTOM_URL}>Custom URL</SelectItem>
        </SelectContent>
      </Select>
      {isCustom && (
        <Input
          aria-label="Workflow git URL"
          placeholder="https://github.com/org/repo"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          className="h-7 w-64 max-w-full"
        />
      )}
      <Button
        size="sm"
        disabled={!canPin}
        onClick={() => createWorkspace.mutate({ workflow })}
      >
        Pin
      </Button>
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
  const { data: catalog } = useWorkflowCatalog()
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
  }, [section, projectLoading, contentsLoading])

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

  if (projectLoading || contentsLoading || !project) return <DetailSkeleton />

  const editable = canEdit(project.effective_role)
  const networks = contents?.networks ?? []
  const runs = contents?.runs ?? []
  const reports = contents?.reports ?? []
  const fileCount = diff.data?.files?.length ?? 0
  const workflowUrl = project.workflow_url
  const catalogEntries = catalog?.entries ?? []
  const catalogEntry = workflowUrl ? matchCatalogEntry(catalogEntries, workflowUrl) : undefined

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
          {workflowUrl ? (
            !catalog ? (
              // Catalog still loading: show the bare url rather than guess
              // "Custom" and have it flip to a display name once it lands.
              <span>{workflowUrl}</span>
            ) : catalogEntry ? (
              <span>{catalogEntry.display_name}</span>
            ) : (
              <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span>{workflowUrl}</span>
                <Badge variant="secondary">Custom</Badge>
              </span>
            )
          ) : editable ? (
            <WorkflowPinControl
              projectId={projectId}
              entries={catalog?.entries ?? []}
              defaultWorkflow={catalog?.default}
            />
          ) : (
            <span className="text-muted-foreground">Not pinned</span>
          )}
        </dd>
        {project.workflow_ref && (
          <>
            <dt className="text-muted-foreground">Pinned ref</dt>
            <dd>
              {project.workflow_ref}
              {project.workflow_sha && (
                <span className="ml-2 text-muted-foreground">{project.workflow_sha.slice(0, 8)}</span>
              )}
            </dd>
          </>
        )}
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
