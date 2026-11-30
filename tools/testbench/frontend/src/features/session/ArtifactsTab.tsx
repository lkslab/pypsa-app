/**
 * The session page's Artifacts tab, showing the named artifacts (specs.yaml,
 * bundle.yaml) as mono text, and the bundle review findings of each study
 * snapshot underneath.
 */
import { ApiError } from "@/lib/api/client"
import type { StudySnapshot } from "@/lib/api/client"
import { useArtifacts } from "@/lib/api/queries"

interface ArtifactsTabProps {
  sessionId: string
}

function snapshotState(snapshot: StudySnapshot): string {
  if (snapshot.dry_run_ok == null) return "no review"
  const state = snapshot.dry_run_ok ? "dry run ok" : "dry run failed"
  return snapshot.review_current ? state : `${state} (stale)`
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
        {data.snapshots.map((snapshot) => (
          <div key={snapshot.stage} className="flex flex-col gap-1 rounded-lg border border-border p-3">
            <div className="flex items-center gap-2">
              <span className="text-sm font-medium capitalize">{snapshot.stage}</span>
              <span className="text-xs text-muted-foreground">{snapshotState(snapshot)}</span>
            </div>
            {(snapshot.review_findings ?? []).map((finding, i) => (
              <p key={i} className="font-mono text-xs">
                {finding}
              </p>
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}
