import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { useTabEntry } from "@/stores/tab-context"
import { closeDeletedTab } from "@/stores/tabs"
import ReportEditor from "./ReportEditor"

/** The workspace-tab surface of a report, for authoring next to a network. */
export default function ReportTab() {
  const { entry } = useTabEntry()
  const reportId = entry.desc.kind === "report" ? entry.desc.reportId : undefined
  if (!reportId) return null
  return (
    <ReportEditor
      reportId={reportId}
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
  )
}
