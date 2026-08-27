import { Check, X } from "lucide-react"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

type ConfirmationState = "pending" | "approved" | "denied"

interface ConfirmationProps {
  toolName: string
  args: Record<string, unknown>
  onApprove: () => void
  onDeny: () => void
  state: ConfirmationState
  className?: string
}

/**
 * Approve or deny a tool call. Ported from Vercel AI Elements onto Base UI and
 * our parts. Dormant until a backend gate emits the tool-approval part.
 */
function Confirmation({ toolName, args, onApprove, onDeny, state, className }: ConfirmationProps) {
  return (
    <Alert data-slot="ai-confirmation" className={cn("flex flex-col gap-2", className)}>
      <AlertDescription className="inline">
        Run <span className="font-medium text-foreground">{toolName}</span>?
      </AlertDescription>
      <pre className="overflow-x-auto rounded-[0.375rem] bg-surface-low p-2 font-mono text-[11px] leading-relaxed">
        {formatArgs(args)}
      </pre>
      {state === "pending" && (
        <div className="flex items-center justify-end gap-2 self-end">
          <Button size="sm" variant="outline" onClick={onDeny}>
            <X />
            Deny
          </Button>
          <Button size="sm" onClick={onApprove}>
            <Check />
            Approve
          </Button>
        </div>
      )}
      {state === "approved" && <span className="self-end text-xs text-muted-foreground">Approved</span>}
      {state === "denied" && <span className="self-end text-xs text-muted-foreground">Denied</span>}
    </Alert>
  )
}

/** Pretty-print arguments, falling back to a string on anything unserializable. */
function formatArgs(args: Record<string, unknown>): string {
  try {
    return JSON.stringify(args, null, 2) ?? String(args)
  } catch {
    return String(args)
  }
}

export { Confirmation }
export type { ConfirmationProps, ConfirmationState }
