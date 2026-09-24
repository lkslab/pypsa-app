import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { useTabEntry } from "@/stores/tab-context"
import { closeDeletedTab } from "@/stores/tabs"
import { PlotDataProvider } from "./plot-data"
import ReportEditor from "./ReportEditor"

/** The workspace-tab surface of a report, for authoring next to a network.
 * `PlotDataProvider` mounts here rather than inside `ReportEditor` itself, so
 * every plot node view under this tab's editor, present or future, shares
 * the one batching context. */
export default function ReportTab() {
  const { entry, groupId } = useTabEntry()
  const reportId = entry.desc.kind === "report" ? entry.desc.reportId : undefined
  if (!reportId) return null
  return (
    <PlotDataProvider>
      <ReportEditor
        reportId={reportId}
        groupId={groupId}
        unavailable={(error, retry) => (
          <div className="flex h-full flex-col gap-3 p-6">
            <ErrorState error={error} onRetry={retry} className="rounded-lg border p-6" />
            <div>
              <Button
                variant="outline"
                size="sm"
                onClick={() => closeDeletedTab({ kind: "report", reportId })}
              >
                Close tab
              </Button>
            </div>
          </div>
        )}
      />
    </PlotDataProvider>
  )
}
