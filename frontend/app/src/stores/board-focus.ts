/**
 * A one-shot request to scroll a network's Results section to one board
 * entry, set by a chart-ref card in the chat before it opens the network tab.
 * The Results view takes it once it is mounted for that path. A store rather
 * than an addressable tab field, which would persist in the URL and re-scroll
 * on every reload (after `features/assistant/new-chat.ts`).
 */
import { create } from "zustand"

export interface BoardFocusTarget {
  /** The network record path whose Results section should scroll. */
  path: string
  /** The board entry to scroll to. */
  entryId: string
}

interface BoardFocusStore {
  target: BoardFocusTarget | null
  request: (path: string, entryId: string) => void
  /** The pending entry for `path`, cleared on the way out; null for another path or none. */
  take: (path: string) => string | null
}

export const useBoardFocus = create<BoardFocusStore>((set, get) => ({
  target: null,
  request: (path, entryId) => set({ target: { path, entryId } }),
  take: (path) => {
    const { target } = get()
    if (!target || target.path !== path) return null
    set({ target: null })
    return target.entryId
  },
}))

export const requestBoardFocus = (path: string, entryId: string) => useBoardFocus.getState().request(path, entryId)
export const takeBoardFocus = (path: string) => useBoardFocus.getState().take(path)
