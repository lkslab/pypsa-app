/**
 * What a streamed message part changes outside the chat. A `chart-ref` means
 * the agent or the figure ranker put a chart on a board (a network's Results,
 * a run's or planned run's Inputs), so that board and its ledger are stale the
 * moment the part lands, ahead of the turn's own tool-result effects, and the
 * scope's tab gains a "new" badge unless it is on screen. Like `queries/`,
 * this reaches into `stores/`, since a part's consequences go past the cache.
 */
import type { QueryClient } from "@tanstack/react-query"
import { scopeTab } from "@/lib/board-scope"
import { isTabVisible, tabKey } from "@/stores/tabs"
import { markUnseen } from "@/stores/unseen"
import type { MessagePart } from "./client"
import { keys } from "./queries/keys"

export function partEffects(part: MessagePart, qc: QueryClient): void {
  if (part.type !== "chart-ref") return
  const scope = { kind: part.scope_kind, id: part.scope_id }
  void qc.invalidateQueries({ queryKey: keys.board(part.project_id, scope) })
  void qc.invalidateQueries({ queryKey: keys.ledger(part.project_id, scope) })
  const key = tabKey(scopeTab(scope))
  if (!isTabVisible(key)) markUnseen(key)
}
