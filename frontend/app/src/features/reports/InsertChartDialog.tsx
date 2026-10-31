/**
 * The Chart slash item's dialog. Charts are inline definitions, so there is no list to pick
 * from: paste a `::chart{...}` directive (the assistant writes them), or ask the assistant.
 * `insert` takes the directive line and is only called for one that parses.
 */
import { useState } from "react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Textarea } from "@/components/ui/textarea"
import { requestNewChat } from "@/features/assistant"
import { definitionFromAttrs } from "@/features/charts"
import { chartAttrsFromLine } from "./doc/chart-node"

export function InsertChartDialog({
  projectId,
  insert,
  open,
  onOpenChange,
}: {
  projectId: string
  /** Replaces the caller's captured block with a chart directive. */
  insert: (directive: string) => void
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const [text, setText] = useState("")
  const [error, setError] = useState<string | null>(null)

  const submit = () => {
    const attrs = chartAttrsFromLine(text)
    if (!attrs) {
      setError("not a ::chart{...} directive")
      return
    }
    const { problem } = definitionFromAttrs(attrs)
    if (problem) {
      setError(`This chart's definition is incomplete: ${problem}`)
      return
    }
    insert(text.trim())
    onOpenChange(false)
  }

  const askAssistant = () => {
    onOpenChange(false)
    requestNewChat(projectId)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Insert chart</DialogTitle>
          <DialogDescription>
            Paste a <code>::chart{"{…}"}</code> directive, or ask the assistant to write one.
          </DialogDescription>
        </DialogHeader>
        <Textarea
          aria-label="Chart directive"
          placeholder='::chart{source="statistics" form="bar" networks="[…]"}'
          value={text}
          onChange={(e) => {
            setText(e.target.value)
            setError(null)
          }}
          className="min-h-28 font-mono text-xs"
        />
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={askAssistant}>
            Ask the assistant
          </Button>
          <Button onClick={submit}>Insert</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
