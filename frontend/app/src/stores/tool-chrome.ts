import { create } from "zustand"
import { persist } from "zustand/middleware"

/**
 * Chrome state for the dock tools — which collapsible sections are folded. Any
 * tool can open a Section, so this is sibling state to stores/docks.ts rather
 * than anything to do with the network editor.
 *
 * The persist key is the pre-split "pypsa-workspace" so existing installs keep
 * their folded sections; nothing else has ever been stored under it.
 */
interface ToolChromeStore {
  /** Collapsed tool sections, keyed by section id. */
  collapsed: Record<string, boolean>
  toggleSection: (id: string) => void
}

export const useToolChromeStore = create<ToolChromeStore>()(
  persist(
    (set) => ({
      collapsed: {},
      toggleSection: (id) => set((s) => ({ collapsed: { ...s.collapsed, [id]: !s.collapsed[id] } })),
    }),
    { name: "pypsa-workspace" },
  ),
)
