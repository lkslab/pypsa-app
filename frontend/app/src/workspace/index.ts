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
 */
export {
  KINDS,
  allFields,
  fieldOf,
  kindOf,
  type DescriptorOf,
  type FieldName,
  type FieldValue,
  type ScratchOf,
  type ScratchSection,
  type TabDescriptor,
  type TabKindId,
} from "./kinds"
export type { FieldCodec } from "./field-codecs"
export type {
  ExplorerCtx,
  ExplorerKind,
  ExplorerGroupSpec,
  ExplorerList,
  ExplorerRowSpec,
  FieldDef,
  LinkRef,
  RowMenuItem,
  ScratchDef,
  SectionDef,
  TabKind,
} from "./types"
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
  focusedGroup,
  focusedGroupIdOf,
  groupsOf,
  isEditorEmpty,
  useTabStore,
} from "./store"
export {
  clearUnseen,
  markUnseen,
  observe,
  retain,
  show,
  unseenLabels,
  useUnseen,
  useUnseenMap,
} from "./attention"
export { viewContext } from "./view-context"
export { openTab, showChat, toggleChat } from "./actions"
export { DEFAULT_FRAME, type FrameState } from "./frame"
export type { ScratchPatch, TabEntry, TabState } from "./types"
export {
  type TabContextValue,
  setFocusedFields,
  useDescriptor,
  useFocusedDescriptor,
  useProjectId,
  useScratch,
  useSetFields,
  useTabEntry,
  useTabField,
} from "./hooks"
export { TabProvider } from "./TabProvider"
export { clearDirty, closeOthers, closeTab, isDirtyKey, markDirty, removeProject } from "./close"
export { UrlSync } from "./UrlSync"
export { EditorArea } from "./EditorArea"
export { OwnerGuard } from "./OwnerGuard"
export { TabPage } from "./TabPage"
export { TabWatchers } from "./TabWatchers"
export { InsideTabPage } from "./section-context"
export { SectionBar } from "./SectionBar"
export { Toolbar } from "./Toolbar"
export { WorkspaceFrame } from "./WorkspaceFrame"
export { ChatToggle } from "./ChatToggle"
export { WorkspaceTitle } from "./WorkspaceTitle"
export { useChatFill } from "./use-chat-fill"
export { useChatShowing } from "./use-chat-showing"
