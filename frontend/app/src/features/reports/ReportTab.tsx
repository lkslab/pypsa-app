import { KINDS, TabPage, useDescriptor } from "@/workspace"

/** The workspace-tab surface of a report, for authoring next to a network. */
export default function ReportTab() {
  const { reportId } = useDescriptor("report")
  return <TabPage kind={KINDS.report} entity={reportId} />
}
