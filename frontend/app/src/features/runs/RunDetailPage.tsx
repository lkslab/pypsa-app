import { useEffect, useMemo, useRef, useState } from "react"
import {
  ArrowDownToLine,
  Ban,
  Calendar,
  CircleAlert,
  Clock,
  Copy,
  ExternalLink,
  FileText,
  GitBranch,
  Globe,
  Lock,
  MessageSquare,
  MoreHorizontal,
  RefreshCw,
  RotateCcw,
  Server,
  Trash2,
} from "lucide-react"
import { useQueryClient } from "@tanstack/react-query"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { ErrorState } from "@/components/list-rows"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Switch } from "@/components/ui/switch"
import { Progress } from "@/components/ui/progress"
import { AppTable } from "@/components/data-table/app-table"
import type { DataTableColumnDef } from "@/components/niko-table/types"
import { IconButton } from "@/components/icon-button"
import { IdentityBar } from "@/components/shell/IdentityBar"
import { SectionTabs, type SectionDef } from "@/components/shell/SectionTabs"
import { LensToggle, type LensOption } from "@/components/shell/LensToggle"
import { Spinner } from "@/components/ui/spinner"
import { Combobox, type ComboboxOption } from "@/components/ui/combobox"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { File, FileDiff } from "@pierre/diffs/react"
import { parseDiffFromFile } from "@pierre/diffs"
import { diffOptions } from "@/lib/diff-theme"
import { useAuth, useIsOwner, useMayWrite } from "@/stores/auth"
import { useIsDark } from "@/stores/theme"
import { useEventSource } from "@/lib/api/sse"
import { ApiError } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { useDocumentTitle } from "@/lib/document-title"
import {
  isTerminalRun,
  useRun,
  useRunConfig,
  useRunConfigDeviations,
  useRuns,
  useRunWorkflow,
  useSetRunVisibility,
  type RunListParams,
} from "@/lib/api/queries"
import { Link, useNavigate, useParams } from "react-router"
import { useUrlField } from "@/stores/use-url-field"
import { formatDuration, humanize, percentOf } from "@/lib/format"
import { DateTime } from "@/components/date-time"
import { DetailSkeleton, TableSkeleton } from "@/components/skeletons"
import { useBreadcrumb } from "@/stores/breadcrumb"
import { showDialog } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { runToForm } from "./run-form"
import {
  AssignProjectItems,
  useProjectLookup,
  reachLabel,
} from "@/features/projects/AssignProjectMenu"
import { RunStatusBadge } from "./status"
import { ruleColumns } from "./workflow-table"
import { WorkdirTree } from "@/features/projects/WorkdirTree"
import { ConfigDeviations } from "@/features/changes/ConfigDeviations"

const STREAM_LABEL: Record<string, string> = {
  open: "streaming",
  connecting: "connecting…",
  done: "stream ended",
  error: "stream unavailable",
}

/** Mounted only while the logs tab is showing, so the stream opens with it. */
function LogViewer({ runId }: { runId: string }) {
  const { lines, status, dropped, reconnect } = useEventSource(`/api/v1/runs/${runId}/logs`)
  const [autoscroll, setAutoscroll] = useState(true)
  const [wrap, setWrap] = useState(true)
  const [query, setQuery] = useState("")
  const scrollRef = useRef<HTMLDivElement>(null)

  // Keep the original line numbers so a filtered view still says where a hit is.
  const shown = useMemo(() => {
    const numbered = lines.map((line, i) => [i + 1, line] as const)
    if (!query.trim()) return numbered
    const needle = query.toLowerCase()
    return numbered.filter(([, line]) => line.toLowerCase().includes(needle))
  }, [lines, query])

  useEffect(() => {
    if (autoscroll && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [shown, autoscroll])

  // Reading back through a live log should not fight the tail. Scrolling away
  // pauses autoscroll; returning to the bottom re-arms it.
  const onScroll = () => {
    const el = scrollRef.current
    if (!el) return
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24
    setAutoscroll(atBottom)
  }

  const copyAll = () => copyToClipboard(shown.map(([, line]) => line).join("\n"))

  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1.5 border-b px-3 py-1.5 text-xs text-muted-foreground">
        <span>
          {STREAM_LABEL[status]}
          {" · "}
          {query.trim() ? `${shown.length} of ${lines.length} lines` : `${lines.length} lines`}
        </span>
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Filter lines…"
          aria-label="Filter log lines"
          className="h-6 w-44 text-xs"
        />
        <label className="flex items-center gap-1.5">
          Wrap
          <Switch checked={wrap} onCheckedChange={setWrap} />
        </label>
        <label className="ml-auto flex items-center gap-1.5">
          Autoscroll
          <Switch checked={autoscroll} onCheckedChange={setAutoscroll} />
        </label>
        <Button variant="outline" size="sm" className="h-6 text-xs" onClick={copyAll}>
          <Copy className="size-3" />
          Copy
        </Button>
        <Button
          variant="outline"
          size="sm"
          className="h-6 text-xs"
          render={<a href={`/api/v1/runs/${runId}/logs?format=text`} download={`run-${runId}.log`} />}
        >
          <ArrowDownToLine className="size-3" />
          Download
        </Button>
      </div>

      {status === "error" && (
        <div className="flex shrink-0 items-center gap-3 border-b border-destructive/40 bg-destructive/10 px-3 py-2 text-xs">
          <span>The log stream stopped. Output since then is missing.</span>
          <Button variant="outline" size="sm" className="ml-auto h-6 text-xs" onClick={reconnect}>
            <RefreshCw className="size-3" />
            Reconnect
          </Button>
        </div>
      )}

      <div
        ref={scrollRef}
        onScroll={onScroll}
        className="min-h-0 flex-1 overflow-auto bg-surface-low p-3 font-mono text-xs leading-5"
      >
        {dropped > 0 && (
          // The head of a Snakemake log is where the failure usually is, so a
          // silently shortened buffer would be worse than an unread one.
          <div className="mb-2 border-b pb-2 text-muted-foreground">
            {dropped.toLocaleString()} earlier lines dropped from this view — download the log for
            the full output.
          </div>
        )}
        {lines.length === 0 ? (
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No log output yet.</EmptyTitle>
            </EmptyHeader>
          </Empty>
        ) : shown.length === 0 ? (
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No lines match “{query}”.</EmptyTitle>
            </EmptyHeader>
          </Empty>
        ) : (
          // plain render of a 5000-line ring buffer; virtualize if it ever lags
          shown.map(([lineNo, line]) => (
            <div key={lineNo} className={wrap ? "whitespace-pre-wrap break-words" : "whitespace-pre"}>
              {line}
            </div>
          ))
        )}
      </div>
    </div>
  )
}

const NO_RULES: Record<string, unknown>[] = []

interface WorkflowData {
  rules?: unknown[]
  rulegraph?: unknown
  errors?: unknown[]
}

/** Workflow errors arrive as strings or objects; render something readable, never "[object Object]". */
function errorLine(e: unknown): string {
  if (typeof e === "string") return e
  if (e && typeof e === "object") {
    const msg = (e as { message?: unknown }).message
    if (typeof msg === "string" && msg.trim()) return msg
    return JSON.stringify(e, null, 2)
  }
  return String(e)
}

/**
 * Why a run failed, shown on the Overview section. The reason exists in the
 * workflow payload but used to sit behind an unmarked sub-tab, so "Failed" plus a
 * wall of log lines was the whole explanation a user got.
 */
function FailureBanner({
  runId,
  onOpenWorkflow,
  onOpenLogs,
}: {
  runId: string
  onOpenWorkflow: () => void
  onOpenLogs: () => void
}) {
  const { data } = useRunWorkflow(runId)
  const errors = ((data ?? {}) as WorkflowData).errors ?? []

  // Not every failure reports a rule error, and "Failed" on its own is not an
  // explanation — point at where the reason will be.
  if (errors.length === 0) {
    return (
      <div className="flex shrink-0 items-center gap-2 border-b border-destructive/40 bg-destructive/10 px-4 py-2.5">
        <CircleAlert className="size-4 shrink-0 text-destructive" />
        <span className="text-sm">
          This run failed without reporting a rule error. The reason is usually near the end of the
          log.
        </span>
        <Button variant="outline" size="sm" className="ml-auto h-6 text-xs" onClick={onOpenLogs}>
          View logs
        </Button>
      </div>
    )
  }

  const text = errors.map(errorLine).join("\n")
  const copy = () => copyToClipboard(text)

  return (
    <div className="shrink-0 border-b border-destructive/40 bg-destructive/10 px-4 py-2.5">
      <div className="flex items-center gap-2">
        <CircleAlert className="size-4 shrink-0 text-destructive" />
        <span className="text-sm font-medium">This run failed</span>
        <div className="ml-auto flex items-center gap-1">
          <Button variant="outline" size="sm" className="h-6 text-xs" onClick={copy}>
            <Copy className="size-3" />
            Copy error
          </Button>
          <Button variant="outline" size="sm" className="h-6 text-xs" onClick={onOpenWorkflow}>
            Rule details
          </Button>
        </div>
      </div>
      <pre className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">
        {text}
      </pre>
    </div>
  )
}

function WorkflowTab({ runId, live }: { runId: string; live: boolean }) {
  const { data, isLoading, error, refetch } = useRunWorkflow(runId, live)
  const wf = (data ?? {}) as WorkflowData
  const rules = Array.isArray(wf.rules) ? (wf.rules as Record<string, unknown>[]) : NO_RULES

  const columns = useMemo(() => ruleColumns(rules), [rules])
  const tableColumns = useMemo<DataTableColumnDef<Record<string, unknown>>[]>(
    () =>
      columns.map((c) => ({
        id: c,
        header: () => <span className="font-mono text-xs">{c}</span>,
        cell: ({ row }) => <span className="font-mono text-xs">{String(row.original[c] ?? "")}</span>,
      })),
    [columns],
  )

  if (isLoading)
    return (
      <div className="p-4">
        <TableSkeleton rows={6} columns={3} />
      </div>
    )
  if (error)
    return (
      <div className="p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
      </div>
    )

  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {wf.errors && wf.errors.length > 0 && (
          <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm">
            <div className="mb-1 font-medium text-destructive">Errors</div>
            <pre className="whitespace-pre-wrap font-mono text-xs">{wf.errors.map(errorLine).join("\n")}</pre>
          </div>
        )}
        {rules.length === 0 ? (
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No rules reported.</EmptyTitle>
            </EmptyHeader>
          </Empty>
        ) : typeof rules[0] === "object" && rules[0] !== null ? (
          <AppTable<Record<string, unknown>> columns={tableColumns} data={rules} />
        ) : (
          <ul className="list-inside list-disc font-mono text-sm">
            {rules.map((rule, i) => (
              <li key={i}>{String(rule)}</li>
            ))}
          </ul>
        )}
      </div>
    </ScrollArea>
  )
}

function OutputsTab({
  projectId,
  runId,
  networks,
  live,
}: {
  projectId: string | undefined
  runId: string
  networks: { id: string; name?: string | null; filename: string }[]
  live: boolean
}) {
  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {networks.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">Promoted networks</div>
            <div className="flex flex-col gap-1">
              {networks.map((n) => (
                <div key={n.id} className="flex items-center gap-2 border-b py-1.5 last:border-b-0">
                  <span className="truncate">{n.name || n.filename}</span>
                  <Button
                    variant="outline"
                    size="sm"
                    className="ml-auto h-7"
                    render={<Link to={`/networks/${n.id}`} />}
                  >
                    <ExternalLink className="size-3.5" />
                    Open
                  </Button>
                </div>
              ))}
            </div>
          </div>
        )}
        <div>
          <div className="mb-2 text-sm font-medium">Workdir files</div>
          <WorkdirTree projectId={projectId} live={live} runId={runId} />
        </div>
      </div>
    </ScrollArea>
  )
}

// Enough recent runs to find the owner's other snapshots to compare against.
const CONFIG_COMPARE_PARAMS: RunListParams = { limit: 100, sort_by: "created_at", sort_dir: "desc" }

const runLabel = (r: { workflow: string; id: string }) => `${r.workflow} · ${r.id.slice(0, 8)}`

type ConfigLens = "deviations" | "raw"

const CONFIG_LENSES: LensOption<ConfigLens>[] = [
  { id: "deviations", label: "Deviations" },
  { id: "raw", label: "Raw" },
]

/**
 * The config file captured when the run was created. Two lenses. The knobs that
 * deviate from stock defaults (the default) and the raw snapshot. Also diffs
 * against another of the owner's snapshotted runs. A compare run overrides the
 * lens. Clearing it restores the lens.
 * Runs from before snapshots existed answer 404 and get an empty state instead.
 */
function ConfigTab({ runId }: { runId: string }) {
  const { runsEnabled, user } = useAuth()
  const isDark = useIsDark()
  const [compareId, setCompareId] = useState<string | null>(null)
  const [lens, setLens] = useState<ConfigLens>("deviations")

  const current = useRunConfig(runId)
  const deviations = useRunConfigDeviations(runId)
  const compared = useRunConfig(compareId ?? undefined)
  const { data: runs } = useRuns(CONFIG_COMPARE_PARAMS, runsEnabled)

  const candidates = (runs?.data ?? []).filter(
    (r) => r.has_config_snapshot && r.id !== runId && (!user || r.owner.username === user.username),
  )
  const currentSummary = runs?.data.find((r) => r.id === runId)
  const currentLabel = currentSummary ? runLabel(currentSummary) : `config · ${runId.slice(0, 8)}`
  const comparedSummary = candidates.find((r) => r.id === compareId)
  const comparedLabel = comparedSummary ? runLabel(comparedSummary) : (compareId?.slice(0, 8) ?? "")

  // Filter the picker on the workflow title and the run's sha, not just the label.
  const compareOptions: ComboboxOption[] = candidates.map((r) => ({
    value: r.id,
    label: runLabel(r),
    keywords: [r.workflow, r.id, r.git_sha ?? ""],
  }))

  const options = diffOptions(isDark)

  // Diffing walks both configs, so recompute only when a side actually changes.
  const fileDiff = useMemo(() => {
    if (!compareId || current.data === undefined || compared.data === undefined) return null
    return parseDiffFromFile(
      { name: comparedLabel, contents: compared.data, lang: "yaml" },
      { name: currentLabel, contents: current.data, lang: "yaml" },
    )
  }, [compareId, current.data, compared.data, comparedLabel, currentLabel])

  if (current.isLoading) return <DetailSkeleton />

  if (current.error instanceof ApiError && current.error.status === 404)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <FileText />
          </EmptyMedia>
          <EmptyTitle>No config snapshot</EmptyTitle>
          <EmptyDescription>
            Runs created before snapshots were introduced don&apos;t have one.
          </EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  if (current.error || current.data === undefined)
    return (
      <div className="p-6">
        <ErrorState
          error={current.error ?? "no snapshot returned"}
          onRetry={() => void current.refetch()}
          className="rounded-lg border p-6"
        />
      </div>
    )

  // Any deviations failure (a 404 with nothing to compare, or a server error)
  // degrades the lens to absent so the raw snapshot is all there is, rather than
  // hanging the deviations view on a spinner it can never fill.
  const showLens = deviations.error == null
  const showDeviations = !compareId && showLens && lens === "deviations"

  return (
    <div className="flex h-full flex-col">
      {(showLens || candidates.length > 0) && (
        <div className="flex shrink-0 items-center gap-2 border-b px-3 py-1.5 text-xs">
          {/* A compare run drives the view on its own, so the lens waits its turn. */}
          {showLens && !compareId && (
            <LensToggle options={CONFIG_LENSES} value={lens} onChange={setLens} className="h-7" />
          )}
          {candidates.length > 0 && (
            <>
              <span className="text-muted-foreground">Compare</span>
              <Combobox
                options={compareOptions}
                value={compareId}
                onSelect={setCompareId}
                placeholder="Run to compare"
                emptyText="No matching runs."
                className="h-7 w-64 text-xs"
                aria-label="Compare with another run"
              />
              {compareId && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-7 text-xs"
                  onClick={() => setCompareId(null)}
                >
                  Single file
                </Button>
              )}
            </>
          )}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-auto text-xs">
        {fileDiff ? (
          <FileDiff fileDiff={fileDiff} options={{ ...options, diffStyle: "split" }} />
        ) : compareId && compared.isLoading ? (
          <div className="p-6">
            <Spinner />
          </div>
        ) : showDeviations ? (
          deviations.data ? (
            <ConfigDeviations deviations={deviations.data.deviations} baseSha={deviations.data.base_sha} />
          ) : (
            <div className="p-6">
              <Spinner />
            </div>
          )
        ) : (
          <File file={{ name: "config.yaml", contents: current.data }} options={options} />
        )}
      </div>
    </div>
  )
}

type Run = NonNullable<ReturnType<typeof useRun>["data"]>

/**
 * The landing section. Job progress, the failure reason when failed, imported
 * networks and a few output files, so a finished run explains itself before the
 * viewer goes hunting through the other sections.
 */
function OverviewTab({
  run,
  runId,
  onOpenSection,
}: {
  run: Run
  runId: string
  onOpenSection: (id: string) => void
}) {
  const failed = run.status === "FAILED" || run.status === "CRASHED"

  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {failed && (
          <FailureBanner
            runId={runId}
            onOpenWorkflow={() => onOpenSection("workflow")}
            onOpenLogs={() => onOpenSection("logs")}
          />
        )}
        <div className="flex flex-col items-start gap-1.5">
          <span className="text-xs text-muted-foreground">Progress</span>
          {run.total_job_count ? (
            <>
              <span className="text-2xl font-semibold tabular-nums">
                {run.jobs_finished ?? 0}/{run.total_job_count}
              </span>
              <Progress value={percentOf(run.jobs_finished, run.total_job_count)} className="w-48" />
              <span className="text-xs text-muted-foreground tabular-nums">
                {percentOf(run.jobs_finished, run.total_job_count)}%
              </span>
            </>
          ) : (
            <span className="text-2xl font-semibold tabular-nums">–</span>
          )}
        </div>
        {run.networks.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">Imported networks</div>
            <div className="flex flex-col gap-1">
              {run.networks.map((n) => (
                <div key={n.id} className="flex items-center gap-2 border-b py-1.5 last:border-b-0">
                  <span className="truncate">{n.name || n.filename}</span>
                  <Button
                    variant="outline"
                    size="sm"
                    className="ml-auto h-7"
                    render={<Link to={`/networks/${n.id}`} />}
                  >
                    <ExternalLink className="size-3.5" />
                    Open
                  </Button>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </ScrollArea>
  )
}

/** Elapsed run time, ticking each second while live and frozen once terminal. */
function DurationChip({
  startedAt,
  completedAt,
  terminal,
}: {
  startedAt: string
  completedAt?: string | null
  terminal: boolean
}) {
  const [, tick] = useState(0)
  useEffect(() => {
    if (terminal) return
    const t = setInterval(() => tick((n) => n + 1), 1000)
    return () => clearInterval(t)
  }, [terminal])
  return (
    <span className="flex items-center gap-1">
      <Clock className="size-3.5" />
      {formatDuration(startedAt, terminal ? completedAt : undefined)}
    </span>
  )
}

const VisibilityIcon = ({ visibility, className }: { visibility: string; className: string }) =>
  visibility === "public" ? <Globe className={className} /> : <Lock className={className} />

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
  const [section, setSection] = useUrlField("section", initialSection.current ?? "logs")

  // The workflow names the run in the header crumb and the tab title, nothing
  // while it loads.
  useBreadcrumb(run ? [{ label: run.workflow }] : [])
  useDocumentTitle(run?.workflow)

  // The last live poll of the workflow tab can predate the final rules, so the
  // flip to a terminal status refreshes it once.
  const qc = useQueryClient()
  const status = run?.status
  const wasLive = useRef(false)
  useEffect(() => {
    if (!status) return
    const terminal = isTerminalRun(status)
    if (wasLive.current && terminal) {
      void qc.invalidateQueries({ queryKey: ["run-workflow", id] })
    }
    wasLive.current = !terminal
  }, [status, id, qc])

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
  const failed = run.status === "FAILED" || run.status === "CRASHED"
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

  const sections: SectionDef[] = [
    { id: "overview", label: "Overview" },
    { id: "logs", label: "Logs" },
    {
      id: "workflow",
      label: "Workflow",
      // The at-a-glance failure signal, now that the banner lives in Overview.
      indicator: failed ? (
        <CircleAlert role="img" aria-label="Run failed" className="ml-1.5 size-3 text-destructive" />
      ) : undefined,
    },
    { id: "outputs", label: "Outputs" },
    { id: "config", label: "Config" },
  ]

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
            {writable && terminal && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => showDialog({ kind: "newRun", initial: runToForm(run) })}
              >
                <RotateCcw className="size-4" />
                Run again
              </Button>
            )}
            {writable && !terminal && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => showDialog({ kind: "cancelRun", id, label })}
              >
                <Ban className="size-4" />
                Cancel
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
        <div className="flex min-w-0 items-center gap-2">
          <span className="min-w-0 truncate text-sm font-medium">{run.workflow}</span>
          <RunStatusBadge status={run.status} />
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

      <SectionTabs sections={sections} value={section} onChange={setSection} />

      <div className="min-h-0 flex-1 border-t">
        {section === "overview" && (
          <OverviewTab run={run} runId={id} onOpenSection={setSection} />
        )}
        {section === "logs" && <LogViewer runId={id} />}
        {section === "workflow" && <WorkflowTab runId={id} live={!terminal} />}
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
