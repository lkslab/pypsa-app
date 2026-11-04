/** The report tab's one section, `ReportEditor` filling the pane. */
import ReportEditor from "./ReportEditor"

export function DocumentSection({ entity: reportId }: { entity: string }) {
  return <ReportEditor reportId={reportId} />
}
