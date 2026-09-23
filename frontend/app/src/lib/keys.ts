export const isMac = typeof navigator !== "undefined" && navigator.platform.toUpperCase().includes("MAC")

export const KEYS = isMac
  ? { palette: "⌘K", sidebar: "⌘B", chat: "⌘⌥B", runs: "⌘J" }
  : { palette: "Ctrl+K", sidebar: "Ctrl+B", chat: "Ctrl+Alt+B", runs: "Ctrl+J" }
