import type { TabDescriptor } from "./kinds"
import { useTabStore } from "./store"

/**
 * Open (or focus) a tab in the focused group, the URL follows via UrlSync. The
 * store brings the editor forward, so a tab is never left hidden behind the
 * mobile full-frame chat.
 */
export function openTab(desc: TabDescriptor, opts?: { groupId?: string }): void {
  useTabStore.getState().open(desc, opts)
}

/** Show the chat on whichever surface the viewport uses. For non-hook intents (palette, new-chat, run links). */
export function showChat(): void {
  useTabStore.getState().showChat()
}

/** Toggle likewise, the non-hook counterpart of the header toggle. */
export function toggleChat(): void {
  useTabStore.getState().toggleChat()
}
