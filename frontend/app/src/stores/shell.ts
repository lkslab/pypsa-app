/**
 * Global shell chrome state, just the tasks popover. Small on purpose, and not
 * persisted, since everything content-like lives in routes or the tab store.
 */
import { create } from "zustand"

interface ShellStore {
  tasksOpen: boolean
  setTasksOpen: (open: boolean) => void
}

export const useShellStore = create<ShellStore>()((set) => ({
  tasksOpen: false,
  setTasksOpen: (tasksOpen) => set({ tasksOpen }),
}))

/** Open the tasks popover — a task starting is exactly when you want to see it. */
export const revealTasks = () => useShellStore.getState().setTasksOpen(true)
