import { CircleAlert, Copy } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useRunWorkflow } from "@/lib/api/queries"
import { copyToClipboard } from "@/lib/clipboard"

interface WorkflowData {
  rules?: unknown[]
  rulegraph?: unknown
  errors?: unknown[]
}

/** Workflow errors arrive as strings or objects; render something readable, never "[object Object]". */
export function errorLine(e: unknown): string {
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
export function FailureBanner({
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
