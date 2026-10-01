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
 * them than the thing named in the title. `children` lists what goes with it.
 */
export function ConfirmDialog({
  title,
  description,
  confirmLabel,
  cancelLabel,
  destructive = true,
  confirmPhrase,
  disabled = false,
  size = "sm",
  children,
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
  size?: "sm" | "md"
  /** Shown between the description and the phrase, e.g. the list of what goes. */
  children?: React.ReactNode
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
      <AlertDialogContent size={size}>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          {description && <AlertDialogDescription>{description}</AlertDialogDescription>}
        </AlertDialogHeader>
        {children}
        {confirmPhrase && (
          <Field>
            <FieldLabel htmlFor={inputId}>
              Type{" "}
              <span className="rounded-sm bg-muted px-1 font-mono text-xs font-medium">
                {confirmPhrase}
              </span>{" "}
              to confirm
            </FieldLabel>
            <Input
              id={inputId}
              autoFocus
              autoComplete="off"
              className="font-mono"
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
            variant={destructive ? "danger" : "default"}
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

/** Names shown per group before the rest collapse into a count. */
const LIST_NAMES = 3

/**
 * What a cascading delete takes with it, one counted row per kind, e.g.
 * "3 networks" followed by the first few names.
 */
export function ConsequenceList({ groups }: { groups: { label: string; items: string[] }[] }) {
  return (
    <ul className="flex flex-col divide-y rounded-lg border px-3">
      {groups.map((g) => {
        const rest = g.items.length - LIST_NAMES
        const names = g.items.slice(0, LIST_NAMES).join(", ") + (rest > 0 ? `, +${rest} more` : "")
        return (
          <li key={g.label} className="grid grid-cols-fields gap-3 py-2 text-sm">
            <span className="font-medium">
              {g.items.length} {g.label}
              {g.items.length === 1 ? "" : "s"}
            </span>
            <span className="min-w-0 truncate text-muted-foreground" title={g.items.join(", ")}>
              {names}
            </span>
          </li>
        )
      })}
    </ul>
  )
}
