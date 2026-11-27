/**
 * The session page's Artifacts tab, showing the named artifacts (specs.yaml,
 * bundle.yaml) as mono text, and each referee check stage's specs verdict
 * findings underneath.
 */
import { ApiError } from "@/lib/api/client"
import type { StageCheck } from "@/lib/api/client"
import { useArtifacts } from "@/lib/api/queries"

interface ArtifactsTabProps {
  sessionId: string
}

interface Finding {
  level: string
  code: string
  msg: string
}

/** `specs` is the `Verdict` JSON verbatim (or null when the check didn't
 * run), so `findings` is read off loosely rather than parsed. */
function findingsOf(verdict: Record<string, unknown> | null): Finding[] {
  const findings = verdict?.findings
  return Array.isArray(findings) ? (findings as Finding[]) : []
}

function checkState(check: StageCheck): string {
  if (check.passed === true) return "passed"
  if (check.passed === false) return "failed"
  return "unavailable"
}

export function ArtifactsTab({ sessionId }: ArtifactsTabProps) {
  const { data, error } = useArtifacts(sessionId)

  if (error) {
    const message = error instanceof ApiError ? error.message : "Failed to load artifacts."
    return <p className="p-4 text-sm text-destructive">{message}</p>
  }

  if (!data) {
    return <p className="p-4 text-sm text-muted-foreground">Loading artifacts…</p>
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-4 overflow-auto p-4">
      <div className="grid gap-3 md:grid-cols-2">
        {data.artifacts.map((artifact) => (
          <div key={artifact.name} className="flex flex-col gap-1.5 rounded-lg border border-border p-3">
            <span className="text-sm font-medium">{artifact.name}</span>
            <pre className="max-h-64 overflow-auto font-mono text-xs whitespace-pre-wrap">
              {artifact.content ?? "not written yet"}
            </pre>
          </div>
        ))}
      </div>
      <div className="flex flex-col gap-3">
        {data.checks.map((check) => {
          const findings = findingsOf(check.specs)
          return (
            <div key={check.stage} className="flex flex-col gap-1 rounded-lg border border-border p-3">
              <div className="flex items-center gap-2">
                <span className="text-sm font-medium capitalize">{check.stage}</span>
                <span className="text-xs text-muted-foreground">{checkState(check)}</span>
              </div>
              {check.detail && <p className="text-xs text-muted-foreground">{check.detail}</p>}
              {findings.map((finding, i) => (
                <p key={i} className="font-mono text-xs">
                  {finding.level} {finding.code}: {finding.msg}
                </p>
              ))}
            </div>
          )
        })}
      </div>
    </div>
  )
}
