/**
 * Which pane the workspace frame shows on mobile while tabs are open, the
 * editor or the full-frame chat. Deliberately not persisted, so a reload lands
 * on the editor, and separate from the persisted desktop chat preference,
 * which mobile never reads or writes. The tab store's open action resets this
 * to "editor", so a tab the user just opened is never hidden behind the chat.
 */
import { create } from "zustand"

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
