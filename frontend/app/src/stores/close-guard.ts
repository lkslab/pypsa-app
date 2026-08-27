/**
 * Closing a tab, with a stop if that would throw work away.
 *
 * Every in-app close path goes through here rather than calling the tab store
 * directly, so the guard cannot be forgotten at one of them. The orchestration of
 * three stores (tabs, dirty, dialogs) sits here to keep tabs.ts pure — it knows
 * nothing about dirtiness or dialogs.
 *
 * Not guarded, deliberately: closeEverywhere and closeDeletedTab, where the
 * resource is already gone and there is nothing left to save it to.
 */
import { showDialog } from "@/stores/dialogs"
import { isDirtyKey } from "@/stores/dirty"
import { groupsOf, useTabStore } from "@/stores/tabs"

export function requestCloseTab(groupId: string, key: string) {
  if (!isDirtyKey(key)) {
    useTabStore.getState().close(groupId, key)
    return
  }
  showDialog({ kind: "discardTab", groupId, key, mode: "close" })
}

/** One confirm covers every dirty tab the close would take with it. */
export function requestCloseOthers(groupId: string, key: string) {
  const group = groupsOf(useTabStore.getState()).find((g) => g.id === groupId)
  const affected = (group?.entries ?? []).filter((e) => e.key !== key)
  if (!affected.some((e) => isDirtyKey(e.key))) {
    useTabStore.getState().closeOthers(groupId, key)
    return
  }
  showDialog({ kind: "discardTab", groupId, key, mode: "closeOthers" })
}
