/**
 * Which tabs hold work that exists only in memory, keyed by tab key.
 *
 * Deliberately generic: the close guard and the tab strip need to know that a tab
 * would lose something, not what kind of thing, so shell code never has to import
 * report internals. Being mid-debounce does not count as dirty — the unmount flush
 * covers that. Only a save that already failed does.
 */
import { create } from "zustand"

interface DirtyStore {
  keys: Record<string, true>
  markDirty: (key: string) => void
  clearDirty: (key: string) => void
}

export const useDirtyStore = create<DirtyStore>((set) => ({
  keys: {},
  markDirty: (key) => set((s) => (s.keys[key] ? s : { keys: { ...s.keys, [key]: true } })),
  clearDirty: (key) =>
    set((s) => {
      if (!s.keys[key]) return s
      const { [key]: _, ...rest } = s.keys
      return { keys: rest }
    }),
}))

export const markDirty = (key: string) => useDirtyStore.getState().markDirty(key)
export const clearDirty = (key: string) => useDirtyStore.getState().clearDirty(key)
export const isDirtyKey = (key: string) => !!useDirtyStore.getState().keys[key]
