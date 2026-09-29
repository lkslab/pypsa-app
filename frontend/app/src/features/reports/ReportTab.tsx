import { TabPage } from "@/components/shell/TabPage"
import { useTabEntry } from "@/stores/tab-context"
import { REPORT_KIND } from "./sections"

/** The workspace-tab surface of a report, for authoring next to a network. */
export default function ReportTab() {
  const { entry } = useTabEntry()
  const reportId = entry.desc.kind === "report" ? entry.desc.reportId : undefined
  if (!reportId) return null
  return <TabPage kind={REPORT_KIND} entity={reportId} />
}
