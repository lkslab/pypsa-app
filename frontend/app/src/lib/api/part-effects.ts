/**
 * What a streamed message part changes outside the chat. A `chart-ref` means
 * the agent or the figure ranker put a chart on a board (a network's Results,
 * a run's or planned run's Inputs): `boardEffects` stales that board, opens or
 * flags its tab, ahead of the turn's own tool-result effects.
 */
import type { QueryClient } from "@tanstack/react-query"
import { boardEffects } from "./board-effects"
import type { MessagePart } from "./client"

export function partEffects(part: MessagePart, qc: QueryClient): void {
  if (part.type !== "chart-ref") return
  boardEffects(part.project_id, { kind: part.scope_kind, id: part.scope_id }, qc)
}
