/**
 * What a streamed message part changes outside the chat. A `chart-ref` means
 * the agent put a chart on a network's Results board, so that board and the
 * network's ledger are stale the moment the part lands, ahead of the turn's
 * own tool-result effects, and the network tab gains a "new" badge unless it
 * is on screen. Like `queries/`, this reaches into `stores/`, since a part's
 * consequences go past the cache.
 */
import type { QueryClient } from "@tanstack/react-query"
import { isTabVisible, tabKey } from "@/stores/tabs"
import { markUnseen } from "@/stores/unseen"
import type { MessagePart } from "./client"
import { keys } from "./queries/keys"

export function partEffects(part: MessagePart, qc: QueryClient): void {
  if (part.type !== "chart-ref") return
  void qc.invalidateQueries({ queryKey: keys.board(part.project_id, part.network_path) })
  void qc.invalidateQueries({ queryKey: keys.ledger(part.project_id, part.network_path) })
  const key = tabKey({ kind: "network", path: part.network_path })
  if (!isTabVisible(key)) markUnseen(key)
}
