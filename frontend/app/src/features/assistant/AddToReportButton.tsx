/**
 * "Add to report", mounted inside `ChatChart`'s pill (and `ChatPlotChart`'s). Renders nothing unless
 * the focused tab is a report with a registered, editable editor.
 * `useInsertTarget` carries that whole gate, this component is just the button.
 */
import { FilePlus2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { useInsertTarget } from "@/features/reports"

export function AddToReportButton({ directive }: { directive: string }) {
  const target = useInsertTarget()
  if (!target) return null

  return (
    <IconButton label="Add to report" type="button" onClick={() => target.insert(directive)}>
      <FilePlus2 className="size-3.5" />
    </IconButton>
  )
}
