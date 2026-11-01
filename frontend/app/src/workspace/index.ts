/**
 * The workspace engine: the one tabbed surface. The store is truth; the URL
 * projects the focused group's active tab, and `UrlSync` is the only writer
 * of the router from the store.
 *
 * Two doors open a tab. `tabHref` builds the link for anything a user may
 * middle-click or copy (`UrlSync` absorbs the navigation); `openTab` is for
 * programmatic opens.
 *
 * Kind cycle rule: `kinds.ts` imports each `features/<kind>/kind.ts` deep; a
 * `kind.ts` imports `@/workspace` as types only and lazy-loads its renderers.
 * `./kinds` is exported first because `stores/workspace-layout` reads `KINDS`
 * while hydrating.
 */
export {
  KINDS,
  allFields,
  fieldOf,
  kindOf,
  type DescriptorOf,
  type FieldName,
  type TabDescriptor,
  type TabKindId,
} from "./kinds"
export type { FieldDef, SectionDef, TabKind } from "./types"
export {
  normalizeField,
  pushFields,
  resolveLocation,
  resolveTab,
  tabHref,
  tabKey,
  type FieldPatch,
  type ResolvedTab,
} from "./codec"
export {
  activeEntry,
  closeDeletedTab,
  focusedGroup,
  focusedGroupIdOf,
  groupsOf,
  isEditorEmpty,
  removeProjectTabs,
  useTabStore,
} from "./store"
export { openTab } from "./open"
export type { ScratchPatch, TabEntry, TabState } from "./types"
export {
  type TabContextValue,
  setFocusedFields,
  useDescriptor,
  useFocusedDescriptor,
  useScratch,
  useSetFields,
  useTabEntry,
  useTabField,
} from "./hooks"
export { TabProvider } from "./TabProvider"
export { clearDirty, isDirtyKey, markDirty, useDirtyStore } from "./dirty"
export { requestCloseTab } from "./close-guard"
export { UrlSync } from "./UrlSync"
export { EditorArea } from "./EditorArea"
export { TabPage } from "./TabPage"
export { InsideTabPage } from "./section-context"
export { SectionBar } from "./SectionBar"
export { Toolbar } from "./Toolbar"
export { WorkspaceFrame, ChatToggle } from "./WorkspaceFrame"
export { WorkspaceTitle } from "./WorkspaceTitle"
export { useChatFill } from "./use-chat-fill"
