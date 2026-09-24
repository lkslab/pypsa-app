export const isMac = typeof navigator !== "undefined" && navigator.platform.toUpperCase().includes("MAC")

export const KEYS = isMac
  ? { palette: "⌘K", sidebar: "⌘B", chat: "⌘⌥B", runs: "⌘J" }
  : { palette: "Ctrl+K", sidebar: "Ctrl+B", chat: "Ctrl+Alt+B", runs: "Ctrl+J" }

/** Whether a keydown's target is already taking text input, so a single-key
 *  shortcut (palette's `/`, the explorer filter's `/`) does not steal it. */
export function isTypingTarget(target: EventTarget | null) {
  const el = target as HTMLElement | null
  return !!el && (el.isContentEditable || el.tagName === "INPUT" || el.tagName === "TEXTAREA")
}
