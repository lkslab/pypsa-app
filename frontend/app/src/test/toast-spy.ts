/**
 * Records what the app toasted. `setup.ts` mocks `sonner` once with a `toast`
 * that pushes here and clears it after every test; tests assert on `toasts()`.
 */
export type ToastKind = "success" | "error" | "warning" | "info"

export interface RecordedToast {
  kind: ToastKind
  message: string
  description?: string
  action?: string
}

let recorded: RecordedToast[] = []
/** The click handlers behind each recorded toast's action, by the toast's index. */
let handlers = new Map<number, () => void>()

export interface ToastOptions {
  description?: unknown
  action?: unknown
}

export function recordToast(kind: ToastKind, message: unknown, options?: ToastOptions): void {
  const entry: RecordedToast = {
    kind,
    message: typeof message === "string" ? message : String(message),
  }
  if (options?.description !== undefined) entry.description = String(options.description)
  const label = (options?.action as { label?: unknown } | undefined)?.label
  if (label !== undefined) entry.action = String(label)
  const onClick = (options?.action as { onClick?: unknown } | undefined)?.onClick
  if (typeof onClick === "function") handlers.set(recorded.length, onClick as () => void)
  recorded.push(entry)
}

export function toasts(): RecordedToast[] {
  return recorded
}

/** Clicks the action of the `index`-th recorded toast, as the user pressing its button. */
export function clickToastAction(index = 0): void {
  const handler = handlers.get(index)
  if (!handler) throw new Error(`toast ${index} has no action to click`)
  handler()
}

export function resetToasts(): void {
  recorded = []
  handlers = new Map()
}
