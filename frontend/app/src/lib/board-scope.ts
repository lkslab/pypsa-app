/**
 * What a board belongs to (lkslab/pypsa-app#495, #496): a network's Results
 * section, the Inputs section of a run or of a study's planned run, or a run's
 * Results section (its scenarios side by side, scope kind `compare`). A scope
 * names the tab its board lives on and the section that shows it.
 */
import type { BoardEntry } from "@/lib/api/client"
import { isSectionVisible, isTabVisible, tabKey, type TabDescriptor } from "@/stores/tabs"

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
  if (scope.kind === "run" || scope.kind === "compare") return { kind: "run", runId: scope.id }
  return { kind: "planned", sessionId: scope.id }
}

/** The tab section that shows a scope's board: a network's or a run's comparisons' Results, else Inputs. */
export function scopeSection(scope: BoardScope): string {
  return scope.kind === "network" || scope.kind === "compare" ? "results" : "inputs"
}

/** The section's name, as a card's "Open in" says it. */
export const SECTION_LABELS: Record<string, string> = { results: "Results", inputs: "Inputs" }

/**
 * Whether the scope's board is what the reader sees: its tab on screen and on
 * the board's section. A planned run's tab has the one section, so the tab
 * being on screen is enough.
 */
export function isScopeOnScreen(scope: BoardScope): boolean {
  const tab = scopeTab(scope)
  const key = tabKey(tab)
  return tab.kind === "planned" ? isTabVisible(key) : isSectionVisible(key, scopeSection(scope))
}
