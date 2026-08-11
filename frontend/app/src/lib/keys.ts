export const isMac = typeof navigator !== "undefined" && navigator.platform.toUpperCase().includes("MAC")

export const KEYS = isMac
  ? { palette: "⌘K", left: "⌘B", bottom: "⌘J", right: "⌘⌥B" }
  : { palette: "Ctrl+K", left: "Ctrl+B", bottom: "Ctrl+J", right: "Ctrl+Alt+B" }
