import { useParams } from "react-router"
import { UnavailablePage } from "@/components/Unavailable"
import ReportView from "./ReportView"

/** The routed page surface of a report. The workspace tab surface is ReportTab. */
export default function ReportPage() {
  const { reportId } = useParams()
  if (!reportId) return null
  return (
    <ReportView
      reportId={reportId}
      unavailable={(message) => (
        <UnavailablePage
          title="This report is unavailable"
          message={message}
          backTo="/reports"
          backLabel="Back to reports"
        />
      )}
    />
  )
}
