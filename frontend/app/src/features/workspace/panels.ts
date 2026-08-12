/** Which workspace side panels are on screen. Persisted like the layout sizes. */
import { create } from "zustand"
import { persist } from "zustand/middleware"

export type WorkspacePanel = "outline" | "inspector"

interface PanelStore {
  outline: boolean
  inspector: boolean
  togglePanel: (panel: WorkspacePanel) => void
  showPanel: (panel: WorkspacePanel) => void
}

export const useWorkspacePanels = create<PanelStore>()(
  persist(
    (set) => ({
      outline: true,
      inspector: true,
      togglePanel: (panel) => set((s) => ({ [panel]: !s[panel] })),
      showPanel: (panel) => set({ [panel]: true }),
    }),
    { name: "pypsa-workspace-panels" },
  ),
)

/** Reveal a panel from outside React — selecting a row peeks the inspector. */
export const showWorkspacePanel = (panel: WorkspacePanel) =>
  useWorkspacePanels.getState().showPanel(panel)
