/**
 * Remembers the last folder browsed in the directory-registration file chooser,
 * across dialog opens. Undefined means "let the server choose", which is cwd.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"

interface FileChooserStore {
  lastDir: string | undefined
  setLastDir: (path: string) => void
}

export const useFileChooserStore = create<FileChooserStore>()(
  persist(
    (set) => ({
      lastDir: undefined,
      setLastDir: (path) => set({ lastDir: path }),
    }),
    {
      name: "pypsa-file-chooser",
      partialize: (s) => ({ lastDir: s.lastDir }),
    },
  ),
)
