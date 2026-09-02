import { useEffect, useId, useRef, useState } from "react"
import { Loader2 } from "lucide-react"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"

/**
 * The one confirm step in this app. It mounts open, because the dialog store
 * decides when it exists, so callers only supply the words and the action.
 *
 * The dialog owns the wait: `onConfirm` hands back the write, and until that
 * settles nothing here closes or is clickable, so a confirmed delete is never
 * confirmed twice and the words stay up until the server has answered.
 *
 * `confirmPhrase` adds a type-it-out gate, for the deletes that take more with
 * them than the thing named in the title.
 */
export function ConfirmDialog({
  title,
  description,
  confirmLabel,
  cancelLabel,
  destructive = true,
  confirmPhrase,
  disabled = false,
  onConfirm,
  onOpenChange,
}: {
  title: string
  description?: React.ReactNode
  /** Verb plus noun, e.g. "Delete network". */
  confirmLabel: string
  /** The safe path, e.g. "Keep network". */
  cancelLabel: string
  destructive?: boolean
  confirmPhrase?: string
  /** Holds the confirm shut while the caller is still fetching its subject. */
  disabled?: boolean
  onConfirm: () => Promise<unknown> | void
  onOpenChange: (open: boolean) => void
}) {
  const [typed, setTyped] = useState("")
  const [pending, setPending] = useState(false)
  const inputId = useId()
  const gated = !!confirmPhrase && typed.trim() !== confirmPhrase

  // The caller closes on success, so the dialog is usually gone before the write
  // settles. The ref keeps that from becoming a state update on nothing.
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const confirm = async () => {
    setPending(true)
    try {
      await onConfirm()
    } finally {
      if (mounted.current) setPending(false)
    }
  }

  return (
    <AlertDialog open onOpenChange={(open) => !pending && onOpenChange(open)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          {description && <AlertDialogDescription>{description}</AlertDialogDescription>}
        </AlertDialogHeader>
        {confirmPhrase && (
          <Field>
            <FieldLabel htmlFor={inputId}>
              Type <span className="font-mono font-medium">{confirmPhrase}</span> to confirm
            </FieldLabel>
            <Input
              id={inputId}
              autoFocus
              autoComplete="off"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
            />
          </Field>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel className="min-w-24" disabled={pending}>
            {cancelLabel}
          </AlertDialogCancel>
          <AlertDialogAction
            className="min-w-24"
            variant={destructive ? "destructive" : "default"}
            disabled={gated || disabled || pending}
            onClick={confirm}
          >
            {pending && <Loader2 className="size-4 animate-spin" />}
            {confirmLabel}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
