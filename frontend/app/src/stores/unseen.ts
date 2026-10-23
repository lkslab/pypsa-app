/**
 * Which tabs hold results the reader has not looked at, keyed by tab key, the
 * tab strip's "new" badge (lkslab/pypsa-app#495). Generic like `dirty.ts`: the
 * strip needs to know a tab gained something, not what.
 *
 * A board's first data is the baseline, never new: a reload must not flag
 * every open network. Later entries mark the key only while the tab is not
 * visible; a visible Results section clears the key itself on mount.
 */
import { create } from "zustand"

interface UnseenStore {
  keys: Record<string, true>
  /** The board entry ids last seen per key, the comparison base for `noteBoard`. */
  baseline: Record<string, readonly string[]>
  mark: (key: string) => void
  clear: (key: string) => void
  noteBoard: (key: string, ids: readonly string[], visible: boolean) => void
}

export const useUnseenStore = create<UnseenStore>((set) => ({
  keys: {},
  baseline: {},
  mark: (key) => set((s) => (s.keys[key] ? s : { keys: { ...s.keys, [key]: true } })),
  clear: (key) =>
    set((s) => {
      if (!s.keys[key]) return s
      const { [key]: _, ...rest } = s.keys
      return { keys: rest }
    }),
  noteBoard: (key, ids, visible) =>
    set((s) => {
      const known = s.baseline[key]
      const baseline = { ...s.baseline, [key]: ids }
      if (!known) return { baseline }
      const seen = new Set(known)
      const fresh = ids.some((id) => !seen.has(id))
      if (!fresh || visible || s.keys[key]) return { baseline }
      return { baseline, keys: { ...s.keys, [key]: true } }
    }),
}))

export const markUnseen = (key: string) => useUnseenStore.getState().mark(key)
export const clearUnseen = (key: string) => useUnseenStore.getState().clear(key)
export const isUnseenKey = (key: string) => !!useUnseenStore.getState().keys[key]
export const noteBoard = (key: string, ids: readonly string[], visible: boolean) =>
  useUnseenStore.getState().noteBoard(key, ids, visible)
