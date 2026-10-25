/**
 * A one-shot request to scroll a board (a network's Results, a run's or
 * planned run's Inputs) to one entry, set by a chart-ref card in the chat
 * before it opens the board's tab. The board view takes it once it is mounted
 * for that scope. A store rather than an addressable tab field, which would
 * persist in the URL and re-scroll on every reload (after
 * `features/assistant/new-chat.ts`).
 */
import { create } from "zustand"
import { scopeKey, type BoardScope } from "@/lib/board-scope"

export interface BoardFocusTarget {
  /** The scope whose board should scroll, by `scopeKey`. */
  scope: string
  /** The board entry to scroll to. */
  entryId: string
}

interface BoardFocusStore {
  target: BoardFocusTarget | null
  request: (scope: BoardScope, entryId: string) => void
  /** The pending entry for `scope`, cleared on the way out; null for another scope or none. */
  take: (scope: BoardScope) => string | null
}

export const useBoardFocus = create<BoardFocusStore>((set, get) => ({
  target: null,
  request: (scope, entryId) => set({ target: { scope: scopeKey(scope), entryId } }),
  take: (scope) => {
    const { target } = get()
    if (!target || target.scope !== scopeKey(scope)) return null
    set({ target: null })
    return target.entryId
  },
}))

export const requestBoardFocus = (scope: BoardScope, entryId: string) =>
  useBoardFocus.getState().request(scope, entryId)
export const takeBoardFocus = (scope: BoardScope) => useBoardFocus.getState().take(scope)
