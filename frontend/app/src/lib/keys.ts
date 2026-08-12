export const isMac = typeof navigator !== "undefined" && navigator.platform.toUpperCase().includes("MAC")

export const KEYS = isMac
  ? { palette: "⌘K", sidebar: "⌘B", inspector: "⌘⌥B" }
  : { palette: "Ctrl+K", sidebar: "Ctrl+B", inspector: "Ctrl+Alt+B" }
