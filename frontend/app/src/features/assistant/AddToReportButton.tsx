/**
 * "Add to report", mounted inside `ChatChart`'s pill. Appends the directive to
 * the focused report tab's report, else the chat session's bound report, and
 * renders nothing when there is neither.
 */
import { useContext } from "react"
import { useNavigate } from "react-router"
import { FilePlus2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { showApiError, useAppendReport, toast } from "@/lib/api/queries"
import { tabHref, useFocusedDescriptor } from "@/workspace"
import { SessionReportContext } from "./session-report"

export function AddToReportButton({ directive }: { directive: string }) {
  const focused = useFocusedDescriptor()
  const sessionReportId = useContext(SessionReportContext)
  const navigate = useNavigate()
  const append = useAppendReport()
  const reportId = focused?.kind === "report" ? focused.reportId : sessionReportId
  if (!reportId) return null

  const add = () =>
    append.mutate(
      { reportId, markdown: directive },
      {
        onSuccess: (report) =>
          toast.success("Added to report", {
            action: {
              label: "Open",
              onClick: () =>
                navigate(
                  tabHref({ kind: "report", reportId: report.id, projectId: report.project_id }),
                ),
            },
          }),
        onError: showApiError,
      },
    )

  return (
    <IconButton label="Add to report" type="button" disabled={append.isPending} onClick={add}>
      <FilePlus2 className="size-3.5" />
    </IconButton>
  )
}
