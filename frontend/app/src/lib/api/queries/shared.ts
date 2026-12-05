/**
 * Cross-domain building blocks for lib/api/queries/*: the filter AST every list
 * query encodes its search and facets into, and the one error toast mutations
 * report through.
 */
import { toast } from "sonner"
import { ApiError } from "@/lib/api/errors"

/** The one door to sonner: components outside lib/api import `toast` from the barrel. */
export { toast }

/** The trailing options every read hook takes, spread last into its `useQuery`. */
export interface ReadOptions {
  enabled?: boolean
  throwOnError?: boolean
}

/**
 * `opts` spread last, except that `enabled` can only narrow the read: the
 * query's own gate (an id present, a listing loaded) never gets lifted by a
 * caller. `ready` is a further gate the hook computes itself.
 */
export const gated = (query: { enabled?: unknown }, opts?: ReadOptions, ready = true) => ({
  ...opts,
  enabled: ready && query.enabled !== false && (opts?.enabled ?? true),
})

export type FilterAst =
  | { type: "text"; value: string }
  | { type: "in"; field: string; values: string[] }
  | { type: "and"; children: FilterAst[] }
  | { type: "or"; children: FilterAst[] }
  | { type: "not"; child: FilterAst }

export function buildFilterQ(search: string, facets: Record<string, string[]>): string | undefined {
  const children: FilterAst[] = []
  if (search.trim()) children.push({ type: "text", value: search.trim() })
  for (const [field, values] of Object.entries(facets)) {
    if (values.length) children.push({ type: "in", field, values })
  }
  if (!children.length) return undefined
  return JSON.stringify(children.length === 1 ? children[0] : { type: "and", children })
}

let viewUsage: (() => void) | undefined

/** What a 402 toast's View usage action does; stores/dialogs sets it, since lib/ sits below the dialogs. */
export function setViewUsageAction(action: () => void) {
  viewUsage = action
}

export function showApiError(error: unknown) {
  if (error instanceof ApiError && error.status === 402 && viewUsage) {
    toast.error(error.message, { action: { label: "View usage", onClick: viewUsage } })
    return
  }
  toast.error(error instanceof Error ? error.message : String(error))
}
