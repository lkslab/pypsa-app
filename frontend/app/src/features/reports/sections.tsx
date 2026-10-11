/**
 * The report tab's kind descriptor, one section, so `TabPage` renders no bar,
 * just `ReportEditor` filling the pane.
 */
import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import type { TabKindDescriptor } from "@/components/shell/tab-kind"
import { useTabEntry } from "@/stores/tab-context"
import { closeDeletedTab } from "@/stores/tabs"
import ReportEditor from "./ReportEditor"

function DocumentSection({ entity: reportId }: { entity: string }) {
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

/** The report tab's entity is the report id. */
export const REPORT_KIND: TabKindDescriptor<string> = {
  sections: [{ id: "document", label: "Document", component: DocumentSection }],
  defaultSection: () => "document",
}
