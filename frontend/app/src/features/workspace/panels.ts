/** Which workspace side panels are on screen. Persisted like the layout sizes. */
import { create } from "zustand"
import { persist } from "zustand/middleware"

export type WorkspacePanel = "outline" | "inspector"

interface PanelStore {
  outline: boolean
  inspector: boolean
  togglePanel: (panel: WorkspacePanel) => void
}

export const useWorkspacePanels = create<PanelStore>()(
  persist(
    (set) => ({
      outline: true,
      inspector: true,
      togglePanel: (panel) => set((s) => ({ [panel]: !s[panel] })),
    }),
    { name: "pypsa-workspace-panels" },
  ),
)
