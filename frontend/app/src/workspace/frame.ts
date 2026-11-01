import { isRecord } from "@/lib/persisted"

/**
 * The workspace frame around the editor: whether the chat column is open, how
 * wide each resizable surface sits, and which pane shows on mobile. `mobileView`
 * is not persisted, so a reload lands on the editor.
 */
export interface FrameState {
  chat: boolean
  /** Per resizable surface id, its react-resizable-panels layout. Opaque here. */
  sizes: Record<string, unknown>
  mobileView: "editor" | "chat"
}

export const DEFAULT_FRAME: FrameState = { chat: true, sizes: {}, mobileView: "editor" }

/** The persisted half of a frame. Fields failing their type check fall back to the default. */
export function parseFrame(raw: unknown): Pick<FrameState, "chat" | "sizes"> {
  const p = isRecord(raw) ? raw : {}
  return {
    chat: typeof p.chat === "boolean" ? p.chat : DEFAULT_FRAME.chat,
    sizes: isRecord(p.sizes) ? p.sizes : {},
  }
}
