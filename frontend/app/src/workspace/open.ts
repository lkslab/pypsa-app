import { useMobileView } from "@/stores/mobile-view"
import type { TabDescriptor } from "./kinds"
import { useTabStore } from "./store"

/**
 * Open (or focus) a tab in the focused group, the URL follows via UrlSync. It
 * brings the editor forward first, so a tab is never left hidden behind the
 * mobile full-frame chat.
 */
export function openTab(desc: TabDescriptor, opts?: { groupId?: string }): void {
  useMobileView.getState().showEditor()
  useTabStore.getState().open(desc, opts)
}
