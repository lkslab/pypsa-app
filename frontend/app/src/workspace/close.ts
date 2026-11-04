/**
 * Closing tabs, with a stop if that would throw work away.
 *
 * Every in-app close goes through here rather than the store's `close`, so the
 * stop cannot be forgotten at one of them. Two exceptions: `removeProject`, whose
 * project is already gone, and the OwnerGuard's close of a tab whose artifact
 * 404s. Neither has anything left to save the edits to.
 */
import { showDialog } from "@/stores/dialogs"
import { groupsOf, useTabStore } from "./store"

export const markDirty = (key: string) => useTabStore.getState().markDirty(key)
export const clearDirty = (key: string) => useTabStore.getState().clearDirty(key)
export const isDirtyKey = (key: string) => !!useTabStore.getState().dirty[key]

export function closeTab(groupId: string, key: string) {
  const store = useTabStore.getState()
  const entry = groupsOf(store)
    .find((g) => g.id === groupId)
    ?.entries.find((e) => e.key === key)
  if (!entry || !isDirtyKey(key)) {
    store.close(groupId, key)
    return
  }
  showDialog({
    kind: "discard-tab",
    tabs: [{ key, desc: entry.desc }],
    mode: "close",
    discard: () => useTabStore.getState().close(groupId, key),
  })
}

/** One confirm covers every dirty tab the close would take with it. */
export function closeOthers(groupId: string, key: string) {
  const store = useTabStore.getState()
  const group = groupsOf(store).find((g) => g.id === groupId)
  const dirty = (group?.entries ?? []).filter((e) => e.key !== key && isDirtyKey(e.key))
  if (dirty.length === 0) {
    store.closeOthers(groupId, key)
    return
  }
  showDialog({
    kind: "discard-tab",
    tabs: dirty.map((e) => ({ key: e.key, desc: e.desc })),
    mode: "closeOthers",
    discard: () => useTabStore.getState().closeOthers(groupId, key),
  })
}

/** Forget a gone project's workspace. Never asks. */
export const removeProject = (projectId: string) => useTabStore.getState().removeProject(projectId)
