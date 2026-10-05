/**
 * Which pane the workspace frame shows on mobile while tabs are open, the
 * editor or the full-frame chat. Deliberately not persisted, so a reload lands
 * on the editor, and separate from the persisted desktop chat preference,
 * which mobile never reads or writes. The tab store's open action resets this
 * to "editor", so a tab the user just opened is never hidden behind the chat.
 */
import { create } from "zustand"
import { isMobileViewport } from "@/hooks/use-mobile"
import { useWorkspaceLayout } from "./workspace-layout"

export type MobileView = "chat" | "editor"

interface MobileViewState {
  view: MobileView
  toggle: () => void
  showEditor: () => void
}

export const useMobileView = create<MobileViewState>()((set) => ({
  view: "editor",
  toggle: () => set((s) => ({ view: s.view === "chat" ? "editor" : "chat" })),
  showEditor: () => set({ view: "editor" }),
}))

/**
 * Show the chat on whichever surface the viewport uses, the mobile view below
 * md, the persisted desktop panel above. The one entry for non-hook chat-show
 * intents (palette, new-chat, run links), so none of them can write the
 * desktop preference on mobile.
 */
export function showChat(): void {
  if (isMobileViewport()) useMobileView.setState({ view: "chat" })
  else useWorkspaceLayout.getState().show("chat")
}

/** Toggle likewise, the non-hook counterpart of the header toggle. */
export function toggleChat(): void {
  if (isMobileViewport()) useMobileView.getState().toggle()
  else useWorkspaceLayout.getState().toggle("chat")
}
