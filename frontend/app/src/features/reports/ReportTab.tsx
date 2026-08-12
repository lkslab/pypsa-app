import { UnavailableTab } from "@/components/Unavailable"
import { useTabEntry } from "@/stores/tab-context"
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
        <UnavailableTab
          title="This report is unavailable"
          message={message}
          desc={{ kind: "report", reportId }}
        />
      )}
    />
  )
}
