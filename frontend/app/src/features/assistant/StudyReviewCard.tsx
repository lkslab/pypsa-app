import { EmbedCard } from "@/components/embed-card"
import { Badge } from "@/components/ui/badge"
import type { StudyView } from "@/lib/api/types"
import { humanize } from "@/lib/format"

/**
 * The chat pane's read of the study's bundle review: the reviewer's summary, a
 * stale badge once the bundle changed after it, then each finding with its
 * severity, target, problem, evidence and proposed fix. Renders nothing until
 * a review is stored.
 */
export function StudyReviewCard({ study }: { study: StudyView | null | undefined }) {
  const review = study?.review
  if (!study || !review) return null

  return (
    <EmbedCard className="mx-auto mb-1.5 w-full max-w-3xl divide-y overflow-hidden">
      <div className="flex flex-wrap items-start gap-2.5 px-2.5 py-1.5 text-2xs">
        <span className="min-w-0 flex-1 font-medium">{review.plain_summary}</span>
        {!study.review_current && (
          <Badge size="sm" variant="warning">
            Stale
          </Badge>
        )}
        <Badge size="sm" variant={review.dry_run_ok ? "success" : "destructive"}>
          {review.dry_run_ok ? "Dry run passed" : "Dry run failed"}
        </Badge>
      </div>
      {(review.findings ?? []).map((finding, i) => (
        <div key={i} className="flex flex-col gap-0.5 px-2.5 py-1.5 text-2xs">
          <div className="flex items-center gap-2">
            <Badge size="sm" variant={finding.severity === "blocking" ? "destructive" : "muted"}>
              {humanize(finding.severity)}
            </Badge>
            <span className="min-w-0 flex-1 truncate font-mono font-medium">{finding.target}</span>
          </div>
          <p>{finding.problem}</p>
          <p className="font-mono text-muted-foreground">{finding.evidence}</p>
          {finding.fix && (
            <p className="text-muted-foreground">
              Fix: set <span className="font-mono">{finding.fix.key}</span> in{" "}
              <span className="font-mono">{finding.fix.file}</span> to{" "}
              <span className="font-mono">{finding.fix.new_value}</span> ({finding.fix.why})
            </p>
          )}
        </div>
      ))}
    </EmbedCard>
  )
}
