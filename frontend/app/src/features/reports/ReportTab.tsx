import { Unplug } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { useTabEntry } from "@/stores/tab-context"
import { closeDeletedTab } from "@/stores/tabs"
import ReportView from "./ReportView"

/** The workspace-tab surface of a report, for authoring next to a network. */
export default function ReportTab() {
  const { entry } = useTabEntry()
  const reportId = entry.desc.kind === "report" ? entry.desc.reportId : undefined
  if (!reportId) return null
  return (
    <ReportView
      reportId={reportId}
      unavailable={(message) => (
        <Empty className="h-full border-0">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Unplug />
            </EmptyMedia>
            <EmptyTitle>This report is unavailable</EmptyTitle>
            <EmptyDescription>{message}</EmptyDescription>
          </EmptyHeader>
          <EmptyContent>
            <Button
              variant="outline"
              onClick={() => closeDeletedTab({ kind: "report", reportId })}
            >
              Close tab
            </Button>
          </EmptyContent>
        </Empty>
      )}
    />
  )
}
