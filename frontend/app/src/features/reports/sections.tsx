/** The report tab's one section, `ReportEditor` filling the pane. */
import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { closeDeletedTab, useTabEntry } from "@/workspace"
import ReportEditor from "./ReportEditor"

export function DocumentSection({ entity: reportId }: { entity: string }) {
  const { groupId } = useTabEntry()
  return (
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
  )
}
