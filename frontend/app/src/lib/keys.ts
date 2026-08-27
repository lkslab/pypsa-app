export const isMac = typeof navigator !== "undefined" && navigator.platform.toUpperCase().includes("MAC")

export const KEYS = isMac
  ? { palette: "⌘K", sidebar: "⌘B", chat: "⌘⌥B" }
  : { palette: "Ctrl+K", sidebar: "Ctrl+B", chat: "Ctrl+Alt+B" }
