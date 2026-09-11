import { CircleAlert, Copy } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import type { RunResponse } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"

/** "key=value" pairs, in the order the job reported them. */
function formatWildcards(wildcards: Record<string, unknown>): string {
  return Object.entries(wildcards)
    .map(([k, v]) => `${k}=${String(v)}`)
    .join(", ")
}

/**
 * Why a run failed, shown on the Overview section. Reads straight off the
 * already-fetched run: `failed_job` names the rule Snakemake was running,
 * `error` is a looser reason (e.g. the workflow never got that far), and
 * neither means the run died without reporting why.
 */
export function FailureBanner({
  run,
  onOpenLogs,
}: {
  run: RunResponse
  onOpenLogs: () => void
}) {
  const { failed_job: failedJob, error } = run

  if (!failedJob && !error) {
    return (
      <div className="flex shrink-0 items-center gap-2 border-b border-destructive/40 bg-destructive/10 px-4 py-2.5">
        <CircleAlert className="size-4 shrink-0 text-destructive" />
        <span className="text-sm">
          This run failed without reporting a rule error. The reason is usually near the end of the
          log.
        </span>
        <Button
          variant="outline"
          size="sm"
          className="ml-auto h-8 text-xs md:h-6"
          onClick={onOpenLogs}
        >
          View logs
        </Button>
      </div>
    )
  }

  const wildcards =
    failedJob?.wildcards && Object.keys(failedJob.wildcards).length > 0
      ? failedJob.wildcards
      : undefined
  const text = failedJob
    ? [
        `rule: ${failedJob.rule}`,
        wildcards ? `wildcards: ${formatWildcards(wildcards)}` : undefined,
        failedJob.error_message,
      ]
        .filter(Boolean)
        .join("\n")
    : (error ?? "")
  const copy = () => copyToClipboard(text)

  return (
    <div className="shrink-0 border-b border-destructive/40 bg-destructive/10 px-4 py-2.5">
      <div className="flex items-center gap-2">
        <CircleAlert className="size-4 shrink-0 text-destructive" />
        <span className="text-sm font-medium">This run failed</span>
        <div className="ml-auto flex items-center gap-1">
          <Button variant="outline" size="sm" className="h-8 text-xs md:h-6" onClick={copy}>
            <Copy className="size-3" />
            Copy error
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="h-8 text-xs md:h-6"
            onClick={onOpenLogs}
          >
            View logs
          </Button>
        </div>
      </div>
      {failedJob ? (
        <div className="mt-1.5 space-y-1 text-sm">
          <div>
            <span className="font-mono text-xs">{failedJob.rule}</span>
            {wildcards && (
              <span className="ml-2 font-mono text-xs text-muted-foreground">
                {formatWildcards(wildcards)}
              </span>
            )}
          </div>
          {failedJob.error_message && <p className="text-sm">{failedJob.error_message}</p>}
          {failedJob.traceback && (
            <Collapsible>
              <CollapsibleTrigger render={<Button variant="ghost" size="sm" className="h-6 px-1 text-xs" />}>
                Traceback
              </CollapsibleTrigger>
              <CollapsibleContent>
                <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">
                  {failedJob.traceback}
                </pre>
              </CollapsibleContent>
            </Collapsible>
          )}
        </div>
      ) : (
        <pre className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">
          {text}
        </pre>
      )}
    </div>
  )
}
