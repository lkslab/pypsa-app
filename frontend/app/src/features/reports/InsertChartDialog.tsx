/**
 * The Chart slash item's dialog. Charts are inline definitions now, so there is no list of
 * stored charts to pick from; until the definition builder lands this points at the
 * assistant, which writes the chart directive. `insert` takes a directive line.
 */
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { requestNewChat } from "@/features/assistant"

export function InsertChartDialog({
  projectId,
  open,
  onOpenChange,
}: {
  projectId: string
  /** Replaces the caller's captured block with a chart directive. */
  insert: (directive: string) => void
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const askAssistant = () => {
    onOpenChange(false)
    requestNewChat(projectId)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Insert chart</DialogTitle>
          <DialogDescription>Charts are drawn from a definition over this project's networks.</DialogDescription>
        </DialogHeader>
        <Empty className="border-0 py-0">
          <EmptyHeader>
            <EmptyTitle>Ask the assistant to create one</EmptyTitle>
            <EmptyDescription>It writes the chart for a report, ready to add.</EmptyDescription>
          </EmptyHeader>
          <EmptyContent>
            <Button variant="outline" size="sm" onClick={askAssistant}>
              Ask the assistant
            </Button>
          </EmptyContent>
        </Empty>
      </DialogContent>
    </Dialog>
  )
}
