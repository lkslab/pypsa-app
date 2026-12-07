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
 * The dialog owns the write. Until `action` settles nothing is clickable, so a
 * delete is never confirmed twice. A reject keeps it open with the error shown.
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
  action,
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
  /** Shown between the description and the confirm phrase. */
  children?: React.ReactNode
  /** The write. Resolving closes the dialog, rejecting shows the message and stays open. */
  action: () => Promise<unknown>
  onOpenChange: (open: boolean) => void
}) {
  const [typed, setTyped] = useState("")
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const inputId = useId()
  const gated = !!confirmPhrase && typed.trim() !== confirmPhrase

  // The store can unmount the dialog before the write settles.
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const confirm = async () => {
    setPending(true)
    setError(null)
    try {
      await action()
    } catch (e) {
      if (mounted.current) setError(e instanceof Error ? e.message : String(e))
      return
    } finally {
      if (mounted.current) setPending(false)
    }
    onOpenChange(false)
  }

  return (
    <AlertDialog open onOpenChange={(open) => !pending && onOpenChange(open)}>
      <AlertDialogContent size={size}>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          {description && <AlertDialogDescription>{description}</AlertDialogDescription>}
        </AlertDialogHeader>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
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

/** What a cascading delete takes with it, one counted row per kind with the first few names. */
/** A group's `unnamed` items are counted but never named, such as other members' private chats. */
export interface ConsequenceGroup {
  label: string
  items: string[]
  unnamed?: { count: number; label: string }
}

export function ConsequenceList({ groups }: { groups: ConsequenceGroup[] }) {
  return (
    <ul className="grid grid-cols-fields divide-y rounded-lg border px-3">
      {groups.map((g) => {
        const rest = g.items.length - LIST_NAMES
        const unnamed = g.unnamed?.count ? `${g.unnamed.count} ${g.unnamed.label}` : null
        const shown = g.items.slice(0, LIST_NAMES).join(", ") + (rest > 0 ? `, +${rest} more` : "")
        const total = g.items.length + (g.unnamed?.count ?? 0)
        return (
          <li key={g.label} className="col-span-2 grid grid-cols-subgrid gap-3 py-2 text-sm">
            <span className="font-medium">
              {total} {g.label}
              {total === 1 ? "" : "s"}
            </span>
            {/* Only the names truncate, so a narrow dialog still shows the unnamed count. */}
            <span
              className="flex min-w-0 gap-1 text-muted-foreground"
              title={[...g.items, unnamed].filter(Boolean).join(", ")}
            >
              {shown && (
                <span className="min-w-0 truncate">
                  {shown}
                  {unnamed && ","}
                </span>
              )}
              {unnamed && <span className="shrink-0">{unnamed}</span>}
            </span>
          </li>
        )
      })}
    </ul>
  )
}
