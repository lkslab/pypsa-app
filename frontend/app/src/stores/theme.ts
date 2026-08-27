import { create } from "zustand"
import { persist } from "zustand/middleware"

export type Theme = "light" | "dark" | "system"

interface ThemeStore {
  theme: Theme
  /** What is actually on screen — tracks the OS scheme while theme is "system". */
  isDark: boolean
  setTheme: (theme: Theme) => void
  syncSystem: () => void
}

function systemDark(): boolean {
  return window.matchMedia("(prefers-color-scheme: dark)").matches
}

function resolveDark(theme: Theme): boolean {
  return theme === "dark" || (theme === "system" && systemDark())
}

function apply(theme: Theme): boolean {
  const dark = resolveDark(theme)
  document.documentElement.classList.toggle("dark", dark)
  // Keep the browser-chrome color in sync when the choice diverges from the OS
  // scheme; the media-scoped tags in index.html only cover the "system" case.
  document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]').forEach((meta) => {
    meta.media = ""
    meta.content = dark ? "#191919" : "#f6f6f6" // --chrome
  })
  return dark
}

export const useThemeStore = create<ThemeStore>()(
  persist(
    (set, get) => ({
      theme: "system",
      isDark: false,
      setTheme: (theme) => set({ theme, isDark: apply(theme) }),
      syncSystem: () => set({ isDark: apply(get().theme) }),
    }),
    {
      name: "pypsa-theme",
      partialize: (s) => ({ theme: s.theme }),
    },
  ),
)

/**
 * Apply the stored theme and follow the OS while it is "system". Called once
 * from main.tsx: importing this store must not touch the DOM, or every module
 * that reads the theme — and every test that loads one of them — would need a
 * document to exist.
 */
export function initTheme(): void {
  useThemeStore.getState().syncSystem()
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (useThemeStore.getState().theme === "system") useThemeStore.getState().syncSystem()
  })
}

/** True when the app is currently rendered dark (re-renders on theme or OS change). */
export const useIsDark = () => useThemeStore((s) => s.isDark)
