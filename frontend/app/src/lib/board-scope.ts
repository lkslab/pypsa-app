/**
 * What a board belongs to (lkslab/pypsa-app#495, #496): a network's Results
 * section, or the Inputs section of a run or of a study's planned run. A scope
 * names the tab its board lives on and the section that shows it.
 */
import type { BoardEntry } from "@/lib/api/client"
import type { TabDescriptor } from "@/stores/tabs"

export type ScopeKind = BoardEntry["scope_kind"]

export interface BoardScope {
  kind: ScopeKind
  /** The network's record path, the run id, or the planning session's id. */
  id: string
}

/** One string per scope, for maps and comparisons. */
export const scopeKey = (scope: BoardScope): string => `${scope.kind}:${scope.id}`

/** The tab a scope's board lives on. */
export function scopeTab(scope: BoardScope): TabDescriptor {
  if (scope.kind === "network") return { kind: "network", path: scope.id }
  if (scope.kind === "run") return { kind: "run", runId: scope.id }
  return { kind: "planned", sessionId: scope.id }
}

/** The tab section that shows a scope's board. */
export const scopeSection = (scope: BoardScope): string => (scope.kind === "network" ? "results" : "inputs")
