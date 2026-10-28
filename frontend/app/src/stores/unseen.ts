/**
 * Which tab sections hold results the reader has not looked at, keyed by tab
 * key then section id: the tab strip's glow, the section bar's dot and the
 * explorer's (lkslab/pypsa-app#495). Generic like `dirty.ts`: the strip needs
 * to know a tab gained something, the section bar which section.
 *
 * A board's first data is the baseline for its slot (tab key and section),
 * never new: a reload must not flag every open network. Later entries mark
 * the slot only while its section is not on screen; a mounted board clears its
 * own slot. A present key always holds at least one section, so `!!keys[key]`
 * reads as "anything unseen on this tab".
 */
import { create } from "zustand"

type Sections = Record<string, true>

interface UnseenStore {
  keys: Record<string, Sections>
  /** The board entry ids last seen per slot (`key#section`), the comparison base for `noteBoard`. */
  baseline: Record<string, readonly string[]>
  mark: (key: string, section: string) => void
  clear: (key: string, section: string) => void
  noteBoard: (key: string, section: string, ids: readonly string[], visible: boolean) => void
}

const slot = (key: string, section: string) => `${key}#${section}`

const withSection = (keys: Record<string, Sections>, key: string, section: string): Record<string, Sections> => ({
  ...keys,
  [key]: { ...keys[key], [section]: true },
})

export const useUnseenStore = create<UnseenStore>((set) => ({
  keys: {},
  baseline: {},
  mark: (key, section) => set((s) => (s.keys[key]?.[section] ? s : { keys: withSection(s.keys, key, section) })),
  clear: (key, section) =>
    set((s) => {
      const sections = s.keys[key]
      if (!sections?.[section]) return s
      const { [section]: _, ...rest } = sections
      const { [key]: __, ...others } = s.keys
      return { keys: Object.keys(rest).length > 0 ? { ...others, [key]: rest } : others }
    }),
  noteBoard: (key, section, ids, visible) =>
    set((s) => {
      const at = slot(key, section)
      const known = s.baseline[at]
      const baseline = { ...s.baseline, [at]: ids }
      if (!known) return { baseline }
      const seen = new Set(known)
      const fresh = ids.some((id) => !seen.has(id))
      if (!fresh || visible || s.keys[key]?.[section]) return { baseline }
      return { baseline, keys: withSection(s.keys, key, section) }
    }),
}))

export const markUnseen = (key: string, section: string) => useUnseenStore.getState().mark(key, section)
export const clearUnseen = (key: string, section: string) => useUnseenStore.getState().clear(key, section)
/** Whether anything on the tab is unseen, whichever section. */
export const isUnseenKey = (key: string) => !!useUnseenStore.getState().keys[key]
export const isUnseenSection = (key: string, section: string) => !!useUnseenStore.getState().keys[key]?.[section]
export const noteBoard = (key: string, section: string, ids: readonly string[], visible: boolean) =>
  useUnseenStore.getState().noteBoard(key, section, ids, visible)

const NONE: Sections = {}

/** The tab's unseen sections, a stable empty object when there are none, for a store selector. */
export const unseenSectionsOf = (s: Pick<UnseenStore, "keys">, key: string): Sections => s.keys[key] ?? NONE
