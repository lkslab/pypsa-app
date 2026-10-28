/**
 * What a board gaining figures changes outside the chat (lkslab/pypsa-app#495,
 * #496). The figure ranker, or the agent's `show_plots`, put entries on a
 * network's Results or on a run's or planned run's Inputs: the board and its
 * ledger are stale, the scope's tab opens on the board's section when it is
 * not open yet (behind the active tab, or, in an empty editor, as the tab the
 * frame splits for), and the board's section is flagged unless it is what the
 * reader sees (a network tab left on its map gets its Results flagged). Reached
 * from the stream's `board` event and from a `chart-ref` part, so a ref-tier
 * figure runs it twice; every step is idempotent. Like `queries/`, this
 * reaches into `stores/`, since the consequences go past the cache.
 */
import type { QueryClient } from "@tanstack/react-query"
import { isScopeOnScreen, scopeSection, scopeTab, type BoardScope } from "@/lib/board-scope"
import { openTab, tabKey, useTabStore } from "@/stores/tabs"
import { markUnseen } from "@/stores/unseen"
import { keys } from "./queries/keys"

export function boardEffects(projectId: string, scope: BoardScope, qc: QueryClient): void {
  void qc.invalidateQueries({ queryKey: keys.board(projectId, scope) })
  void qc.invalidateQueries({ queryKey: keys.ledger(projectId, scope) })
  const tab = scopeTab(scope)
  const key = tabKey(tab)
  if (useTabStore.getState().activeProjectId === projectId) {
    // A planned run has the one section; a network or run tab would otherwise
    // open on its map or overview, and never show (or clear) what is new.
    openTab(tab, { background: true, state: tab.kind === "planned" ? {} : { section: scopeSection(scope) } })
  }
  // After the open: in an empty editor the tab is now on screen on the board's
  // section, nothing to flag.
  if (!isScopeOnScreen(scope)) markUnseen(key, scopeSection(scope))
}
