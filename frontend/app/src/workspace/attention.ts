import { create } from "zustand"
import { kindOf, type TabDescriptor } from "./kinds"

/**
 * In-memory unseen flags keyed by tab key and section id, never persisted.
 */
interface AttentionState {
  /** Flagged section ids per tab key. */
  unseen: Record<string, readonly string[]>
  /** The entry ids last seen per tab key and section id. */
  baselines: Record<string, Record<string, ReadonlySet<string>>>
  /** Mount count per tab key and section id, above zero when on screen. */
  visible: Record<string, Record<string, number>>
}

const EMPTY: readonly string[] = []
const INITIAL: AttentionState = { unseen: {}, baselines: {}, visible: {} }

export const useAttention = create<AttentionState>(() => INITIAL)

const isVisible = (s: AttentionState, tabKey: string, sectionId: string) =>
  (s.visible[tabKey]?.[sectionId] ?? 0) > 0

function flagged(s: AttentionState, tabKey: string, sectionId: string) {
  return (s.unseen[tabKey] ?? EMPTY).includes(sectionId)
}

function withFlag(s: AttentionState, tabKey: string, sectionId: string): AttentionState {
  return {
    ...s,
    unseen: {
      ...s.unseen,
      [tabKey]: [...(s.unseen[tabKey] ?? EMPTY), sectionId],
    },
  }
}

function withoutFlag(s: AttentionState, tabKey: string, sectionId: string): AttentionState {
  if (!flagged(s, tabKey, sectionId)) return s
  const rest = (s.unseen[tabKey] ?? EMPTY).filter((id) => id !== sectionId)
  const unseen = { ...s.unseen }
  if (rest.length) unseen[tabKey] = rest
  else delete unseen[tabKey]
  return { ...s, unseen }
}

/** Flag a slot, unless it is on screen. */
export function markUnseen(tabKey: string, sectionId: string) {
  useAttention.setState((s) =>
    isVisible(s, tabKey, sectionId) || flagged(s, tabKey, sectionId)
      ? s
      : withFlag(s, tabKey, sectionId),
  )
}

export function clearUnseen(tabKey: string, sectionId: string) {
  useAttention.setState((s) => withoutFlag(s, tabKey, sectionId))
}

/**
 * Feed a slot's latest entry ids. The first call sets the baseline, and a later new id flags
 * the slot unless it is visible.
 */
export function observe(tabKey: string, sectionId: string, ids: readonly string[]) {
  useAttention.setState((s) => {
    const known = s.baselines[tabKey]?.[sectionId]
    const baselines = {
      ...s.baselines,
      [tabKey]: { ...s.baselines[tabKey], [sectionId]: new Set(ids) },
    }
    const next = { ...s, baselines }
    if (!known || !ids.some((id) => !known.has(id))) return next
    if (isVisible(s, tabKey, sectionId) || flagged(s, tabKey, sectionId)) return next
    return withFlag(next, tabKey, sectionId)
  })
}

/** Count a slot as on screen and clear its flag, returning an idempotent hide function. */
export function show(tabKey: string, sectionId: string): () => void {
  useAttention.setState((s) => {
    const count = s.visible[tabKey]?.[sectionId] ?? 0
    const cleared = withoutFlag(s, tabKey, sectionId)
    return {
      ...cleared,
      visible: {
        ...s.visible,
        [tabKey]: { ...s.visible[tabKey], [sectionId]: count + 1 },
      },
    }
  })
  let hidden = false
  return () => {
    if (hidden) return
    hidden = true
    useAttention.setState((s) => {
      const count = s.visible[tabKey]?.[sectionId] ?? 0
      return {
        ...s,
        visible: {
          ...s.visible,
          [tabKey]: {
            ...s.visible[tabKey],
            [sectionId]: Math.max(0, count - 1),
          },
        },
      }
    })
  }
}

/** Drop flags and baselines of tab keys no longer open. */
export function retain(openKeys: Iterable<string>) {
  const open = new Set(openKeys)
  useAttention.setState((s) => {
    const stale = (o: Record<string, unknown>) => Object.keys(o).some((k) => !open.has(k))
    if (!stale(s.unseen) && !stale(s.baselines)) return s
    const keep = <T>(o: Record<string, T>) =>
      Object.fromEntries(Object.entries(o).filter(([k]) => open.has(k)))
    return { ...s, unseen: keep(s.unseen), baselines: keep(s.baselines) }
  })
}

/** Reset to an empty store for tests. */
export function resetAttention() {
  useAttention.setState(INITIAL, true)
}

/** The flagged section ids of one tab, as a stable list. */
export function useUnseen(tabKey: string): readonly string[] {
  return useAttention((s) => s.unseen[tabKey] ?? EMPTY)
}

export function useUnseenMap(): Record<string, readonly string[]> {
  return useAttention((s) => s.unseen)
}

/** The attention label of each flagged section id, skipping sections that declare none. */
export function unseenLabels(desc: TabDescriptor, sectionIds: readonly string[]): string[] {
  const sections = kindOf(desc).sections
  return sectionIds.flatMap((id) => {
    const label = sections.find((s) => s.id === id)?.unseenLabel
    return label ? [label] : []
  })
}
