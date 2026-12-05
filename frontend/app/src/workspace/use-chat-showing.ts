/**
 * Whether the chat toggle is on: the persisted desktop preference above `md`,
 * the non-persisted mobile view below it. The chat-fill state is not folded in,
 * callers that care check `useChatFill` as well.
 */
import { useIsMobile } from "@/hooks/use-mobile"
import { useTabStore } from "./store"

export function useChatShowing(): boolean {
  const isMobile = useIsMobile()
  const desktopChat = useTabStore((s) => s.frame.chat)
  const mobileChat = useTabStore((s) => s.frame.mobileView === "chat")
  return isMobile ? mobileChat : desktopChat
}
