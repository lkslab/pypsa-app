/** The report tab's one section, `ReportEditor` filling the pane. */
import { ErrorState } from "@/components/list-rows"
import ReportEditor from "./ReportEditor"

export function DocumentSection({ entity: reportId }: { entity: string }) {
  return (
    <ReportEditor
      reportId={reportId}
      unavailable={(error, retry) => (
        <div className="flex h-full flex-col gap-3 p-6">
          <ErrorState error={error} onRetry={retry} className="rounded-lg border p-6" />
        </div>
      )}
    />
  )
}
