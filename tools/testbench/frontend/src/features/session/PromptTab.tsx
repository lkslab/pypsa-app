/**
 * The session page's Prompt tab, showing the selected turn's reconstructed
 * model request as plain text, or - once a turn is picked via `DiffPicker` - a
 * unified diff against it.
 */
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { ApiError } from "@/lib/api/client"
import { usePrompt, usePromptDiff } from "@/lib/api/queries"
import { DiffPicker } from "./DiffPicker"

interface PromptTabProps {
  sessionId: string
  messageId: string | undefined
}

function DiffLine({ line }: { line: string }) {
  const tint =
    line.startsWith("+") && !line.startsWith("+++")
      ? "text-success"
      : line.startsWith("-") && !line.startsWith("---")
        ? "text-destructive"
        : line.startsWith("@@") || line.startsWith("---") || line.startsWith("+++")
          ? "text-muted-foreground"
          : ""
  // A blank diff line still needs height, hence the non-breaking space.
  return <div className={tint}>{line || " "}</div>
}

/** A query failure's message, generic when it isn't the uniform `ApiError` shape. */
function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong."
}

/** A 409 ("no model request yet"/project-less session) reads fine muted; any
 * other failure (404 unknown turn, 502 app unreachable) needs to stand out. */
function errorClassName(error: unknown): string {
  return error instanceof ApiError && error.status === 409 ? "text-muted-foreground" : "text-destructive"
}

export function PromptTab({ sessionId, messageId }: PromptTabProps) {
  const [pickerOpen, setPickerOpen] = useState(false)
  const [diffRef, setDiffRef] = useState<string | undefined>(undefined)

  const currentRef = messageId ? `${sessionId}/${messageId}` : undefined
  const prompt = usePrompt(sessionId, messageId)
  // `prompt_diff(a, b)` renders `a` as the old side and `b` as the new one, so
  // the picked baseline is `a` and the current turn (what "Diff against…" is
  // diffing against) is `b` - matching the "Back to prompt" affordance's frame.
  const diff = usePromptDiff(diffRef, diffRef ? currentRef : undefined)

  if (!messageId) {
    return <p className="p-4 text-sm text-muted-foreground">Select a turn to see its prompt.</p>
  }

  if (diffRef) {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <div className="flex shrink-0 items-center gap-2 border-b border-border p-2">
          <Button variant="outline" size="sm" onClick={() => setDiffRef(undefined)}>
            Back to prompt
          </Button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-4 font-mono text-xs">
          {diff.error ? (
            <p className={errorClassName(diff.error)}>{errorMessage(diff.error)}</p>
          ) : !diff.data ? (
            <p className="text-muted-foreground">Loading diff…</p>
          ) : diff.data.diff === "" ? (
            <p className="text-muted-foreground">prompts are identical</p>
          ) : (
            diff.data.diff.split("\n").map((line, i) => <DiffLine key={i} line={line} />)
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center justify-between border-b border-border p-2">
        <Button variant="outline" size="sm" onClick={() => setPickerOpen(true)}>
          Diff against…
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-4">
        {prompt.error ? (
          <p className={`text-sm ${errorClassName(prompt.error)}`}>{errorMessage(prompt.error)}</p>
        ) : !prompt.data ? (
          <p className="text-sm text-muted-foreground">Loading prompt…</p>
        ) : (
          <pre className="font-mono text-xs whitespace-pre-wrap">{prompt.data.text}</pre>
        )}
      </div>
      <DiffPicker
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        currentSessionId={sessionId}
        onPick={(ref) => {
          setDiffRef(ref)
          setPickerOpen(false)
        }}
      />
    </div>
  )
}
