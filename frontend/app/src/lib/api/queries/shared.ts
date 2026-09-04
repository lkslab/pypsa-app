/**
 * Cross-domain building blocks for lib/api/queries/*: the filter AST every list
 * query encodes its search and facets into, the "who can see this now" sentence
 * a visibility change shows, and the one error toast mutations report through.
 */
import { toast } from "sonner"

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

/** One sentence for "who can see this now", shared by networks and runs. */
export const visibilityMessage = (subject: string, visibility: "public" | "private") =>
  visibility === "public"
    ? `${subject} is now public — everyone signed in to this server can open it`
    : `${subject} is now private`

export function showApiError(error: unknown) {
  toast.error(error instanceof Error ? error.message : String(error))
}
