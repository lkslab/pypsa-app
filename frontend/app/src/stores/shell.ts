/**
 * Global shell chrome state: the nav sidebar and the tasks popover. Small on
 * purpose — everything content-like lives in routes or the workspace tab store.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"

interface ShellStore {
  sidebarCollapsed: boolean
  toggleSidebar: () => void
  tasksOpen: boolean
  setTasksOpen: (open: boolean) => void
}

export const useShellStore = create<ShellStore>()(
  persist(
    (set) => ({
      sidebarCollapsed: false,
      toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
      tasksOpen: false,
      setTasksOpen: (tasksOpen) => set({ tasksOpen }),
    }),
    {
      name: "pypsa-shell",
      partialize: ({ sidebarCollapsed }) => ({ sidebarCollapsed }),
    },
  ),
)

/** Open the tasks popover — a task starting is exactly when you want to see it. */
export const revealTasks = () => useShellStore.getState().setTasksOpen(true)
