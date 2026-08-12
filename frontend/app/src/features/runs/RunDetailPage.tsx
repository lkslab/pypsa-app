import { useEffect, useMemo, useRef, useState } from "react"
import {
  ArrowDownToLine,
  Ban,
  CircleAlert,
  Copy,
  Download,
  ExternalLink,
  FileText,
  Globe,
  Loader2,
  Lock,
  RefreshCw,
  RotateCcw,
  Trash2,
} from "lucide-react"
import { toast } from "sonner"
import { useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Switch } from "@/components/ui/switch"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Spinner } from "@/components/ui/spinner"
import { Denied } from "@/components/Denied"
import { UnavailablePage } from "@/components/Unavailable"
import { useAuth, useMayWrite } from "@/stores/auth"
import { useEventSource } from "@/lib/api/sse"
import {
  isTerminalRun,
  useRun,
  useRunOutputs,
  useRunWorkflow,
  useSetRunVisibility,
} from "@/lib/api/queries"
import { Link, useParams, useSearchParams } from "react-router"
import { formatBytes, formatDate } from "@/lib/format"
import { showDialog } from "@/stores/dialogs"
import { runToForm } from "./run-form"
import { RunProgress, RunStatusBadge } from "./status"
import { ruleColumns } from "./workflow-table"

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
  const [copied, setCopied] = useState(false)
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

  const copyAll = async () => {
    try {
      await navigator.clipboard.writeText(shown.map(([, line]) => line).join("\n"))
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      toast.error("Could not copy to the clipboard")
    }
  }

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
          {copied ? "Copied" : "Copy"}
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
          <span className="text-muted-foreground">No log output yet.</span>
        ) : shown.length === 0 ? (
          <span className="text-muted-foreground">No lines match “{query}”.</span>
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
  errors?: string[]
}

/**
 * Why a run failed, in the header. The reason exists in the workflow payload but
 * used to sit behind an unmarked sub-tab, so "Failed" plus a wall of log lines
 * was the whole explanation a user got.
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
  const [copied, setCopied] = useState(false)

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

  const text = errors.join("\n")
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      toast.error("Could not copy to the clipboard")
    }
  }

  return (
    <div className="shrink-0 border-b border-destructive/40 bg-destructive/10 px-4 py-2.5">
      <div className="flex items-center gap-2">
        <CircleAlert className="size-4 shrink-0 text-destructive" />
        <span className="text-sm font-medium">This run failed</span>
        <div className="ml-auto flex items-center gap-1">
          <Button variant="outline" size="sm" className="h-6 text-xs" onClick={copy}>
            <Copy className="size-3" />
            {copied ? "Copied" : "Copy error"}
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
  const { data, isLoading, error } = useRunWorkflow(runId, live)
  const wf = (data ?? {}) as WorkflowData
  const rules = Array.isArray(wf.rules) ? (wf.rules as Record<string, unknown>[]) : NO_RULES

  const columns = useMemo(() => ruleColumns(rules), [rules])

  if (isLoading) return <Spinner />
  if (error)
    return (
      <div className="p-6 text-sm text-muted-foreground">
        Workflow information unavailable: {error instanceof Error ? error.message : String(error)}
      </div>
    )

  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {wf.errors && wf.errors.length > 0 && (
          <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm">
            <div className="mb-1 font-medium text-destructive">Errors</div>
            <pre className="whitespace-pre-wrap font-mono text-xs">{wf.errors.join("\n")}</pre>
          </div>
        )}
        {rules.length === 0 ? (
          <div className="text-sm text-muted-foreground">No rules reported.</div>
        ) : typeof rules[0] === "object" && rules[0] !== null ? (
          <Table>
            <TableHeader>
              <TableRow>
                {columns.map((c) => (
                  <TableHead key={c} className="font-mono text-xs">
                    {c}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {rules.map((rule, i) => (
                <TableRow key={i}>
                  {columns.map((c) => (
                    <TableCell key={c} className="font-mono text-xs">
                      {String((rule as Record<string, unknown>)[c] ?? "")}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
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
  runId,
  networks,
  live,
}: {
  runId: string
  networks: { id: string; name?: string | null; filename: string }[]
  live: boolean
}) {
  const { data: outputs, isLoading, error } = useRunOutputs(runId, live)

  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {networks.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">Imported networks</div>
            <div className="flex flex-col gap-1">
              {networks.map((n) => (
                <div key={n.id} className="flex items-center gap-2 rounded-md border bg-card px-3 py-2 text-sm">
                  <span className="truncate">{n.name || n.filename}</span>
                  <Button
                    variant="outline"
                    size="sm"
                    className="ml-auto h-7"
                    render={<Link to={`/workspace/networks/${n.id}`} />}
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
          <div className="mb-2 text-sm font-medium">Output files</div>
          {isLoading ? (
            <Loader2 className="size-5 animate-spin text-muted-foreground" />
          ) : error ? (
            <div className="text-sm text-muted-foreground">
              Outputs unavailable: {error instanceof Error ? error.message : String(error)}
            </div>
          ) : !outputs || outputs.length === 0 ? (
            <div className="text-sm text-muted-foreground">No output files.</div>
          ) : (
            <div className="rounded-md border bg-card">
              {outputs.map((f) => (
                <div key={f.path} className="flex items-center gap-2 border-b px-3 py-1.5 text-sm last:border-b-0">
                  <FileText className="size-3.5 shrink-0 text-muted-foreground" />
                  <span className="truncate font-mono text-xs">{f.path}</span>
                  <span className="ml-auto shrink-0 text-xs text-muted-foreground">{formatBytes(f.size)}</span>
                  <Button
                    variant="ghost"
                    size="icon"
                    className="size-6"
                    render={<a href={`/api/v1/runs/${runId}/outputs/${encodeURIComponent(f.path)}`} download />}
                  >
                    <Download className="size-3.5" />
                  </Button>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </ScrollArea>
  )
}

function ConfigTab({ run }: { run: object }) {
  return (
    <ScrollArea className="h-full">
      <pre className="p-4 font-mono text-xs leading-5">{JSON.stringify(run, null, 2)}</pre>
    </ScrollArea>
  )
}

const VisibilityIcon = ({ visibility, className }: { visibility: string; className: string }) =>
  visibility === "public" ? <Globe className={className} /> : <Lock className={className} />

export default function RunDetailPage() {
  const { runId: id } = useParams()
  const { runsEnabled, mode } = useAuth()
  const mayWrite = useMayWrite()
  // Hooks run before the guards below, so the id is withheld rather than the
  // call skipped: a server with runs off has nothing to answer with.
  const { data: run, isLoading, error } = useRun(runsEnabled ? id : undefined)
  const setVisibility = useSetRunVisibility()
  // The sub-tab rides the URL, so a logs link and an outputs link are different
  // addresses; switching is a refinement of the same place, hence replace.
  const [searchParams, setSearchParams] = useSearchParams()
  const tab = searchParams.get("tab") ?? "logs"
  const setTab = (next: string) =>
    setSearchParams(next === "logs" ? {} : { tab: next }, { replace: true })

  // The last live poll of the workflow and outputs tabs can predate the final
  // rules and files, so the flip to a terminal status refreshes both once.
  const qc = useQueryClient()
  const status = run?.status
  const wasLive = useRef(false)
  useEffect(() => {
    if (!status) return
    const terminal = isTerminalRun(status)
    if (wasLive.current && terminal) {
      void qc.invalidateQueries({ queryKey: ["run-workflow", id] })
      void qc.invalidateQueries({ queryKey: ["run-outputs", id] })
    }
    wasLive.current = !terminal
  }, [status, id, qc])

  if (mode === "loading") return null
  if (!runsEnabled) return <Denied>Runs are not enabled on this server.</Denied>
  if (!id) return null

  // A page pointing at a run that is gone (deleted elsewhere, stale deep link).
  // Without this the header sits on its spinner forever. Only fires when nothing
  // ever loaded, since a failed poll of a run already on screen is not gone.
  if (error && !run) {
    return (
      <UnavailablePage
        title="This run is unavailable"
        message={error instanceof Error ? error.message : String(error)}
        backTo="/runs"
        backLabel="Back to runs"
      />
    )
  }

  const terminal = run ? isTerminalRun(run.status) : false
  const failed = run?.status === "FAILED" || run?.status === "ERROR"
  const label = run?.workflow ?? id
  const writable = !!run && mayWrite(run.owner.username)

  // Taking access away needs no confirm; handing it out does.
  const toggleVisibility = () => {
    if (!run) return
    if (run.visibility === "public") setVisibility.mutate({ id, visibility: "private" })
    else showDialog({ kind: "publishRun", id, label: run.workflow })
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-3 border-b bg-sidebar px-4 py-2.5">
        {isLoading || !run ? (
          <Loader2 className="size-4 animate-spin text-muted-foreground" />
        ) : (
          <>
            <div className="min-w-0">
              <div className="max-w-96 truncate text-sm font-medium">{run.workflow}</div>
              <div className="text-xs text-muted-foreground">
                {run.git_sha?.slice(0, 8) ?? run.git_ref ?? "default"} · {run.backend.name} ·{" "}
                {formatDate(run.created_at)}
              </div>
            </div>
            <RunStatusBadge status={run.status} />
            <RunProgress finished={run.jobs_finished} total={run.total_job_count} />
            <div className="ml-auto flex items-center gap-1">
              {writable ? (
                <Button variant="ghost" size="sm" onClick={toggleVisibility}>
                  <VisibilityIcon visibility={run.visibility} className="size-4" />
                  {run.visibility}
                </Button>
              ) : (
                <span className="flex items-center gap-1 px-2 text-xs text-muted-foreground">
                  <VisibilityIcon visibility={run.visibility} className="size-3.5" />
                  {run.visibility}
                </span>
              )}
              {writable && (
                <>
                  {terminal && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => showDialog({ kind: "newRun", initial: runToForm(run) })}
                    >
                      <RotateCcw className="size-4" />
                      Run again
                    </Button>
                  )}
                  {!terminal && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => showDialog({ kind: "cancelRun", id, label })}
                    >
                      <Ban className="size-4" />
                      Cancel
                    </Button>
                  )}
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => showDialog({ kind: "deleteRun", id, label })}
                  >
                    <Trash2 className="size-4" />
                    Delete
                  </Button>
                </>
              )}
            </div>
          </>
        )}
      </div>

      {failed && (
        <FailureBanner
          runId={id}
          onOpenWorkflow={() => setTab("workflow")}
          onOpenLogs={() => setTab("logs")}
        />
      )}

      <Tabs value={tab} onValueChange={setTab} className="min-h-0 flex-1 gap-0">
        <TabsList className="m-2 shrink-0">
          <TabsTrigger value="logs">Logs</TabsTrigger>
          <TabsTrigger value="workflow">
            Workflow
            {failed && <span className="ml-1.5 size-1.5 rounded-full bg-destructive" />}
          </TabsTrigger>
          <TabsTrigger value="outputs">Outputs</TabsTrigger>
          <TabsTrigger value="config">Config</TabsTrigger>
        </TabsList>
        <div className="min-h-0 flex-1 border-t">
          {tab === "logs" && <LogViewer runId={id} />}
          {tab === "workflow" && <WorkflowTab runId={id} live={!!run && !terminal} />}
          {tab === "outputs" && <OutputsTab runId={id} networks={run?.networks ?? []} live={!!run && !terminal} />}
          {tab === "config" && run && <ConfigTab run={run} />}
        </div>
      </Tabs>
    </div>
  )
}
