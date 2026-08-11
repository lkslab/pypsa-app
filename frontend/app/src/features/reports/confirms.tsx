import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteReport } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

type DeleteRequest = Extract<DialogRequest, { kind: "deleteReport" }>

export function DeleteReportConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteReport()
  return (
    <ConfirmDialog
      title="Delete report?"
      // Charts and prose are authored here, so say what is lost. The attached
      // networks are only referenced and survive.
      description={`“${request.label}” and everything written in it will be permanently deleted. The networks it reads stay.`}
      onConfirm={() => remove.mutate(request.id)}
      onOpenChange={onOpenChange}
    />
  )
}
