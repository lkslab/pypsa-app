import { PanelRight } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { useIsMobile } from "@/hooks/use-mobile"
import { KEYS } from "@/lib/keys"
import { toggleChat } from "./actions"
import { useTabStore } from "./store"
import { useChatFill } from "./use-chat-fill"

/** The one chat toggle, persisted on desktop and the mobile view below `md`. */
export function ChatToggle() {
  const desktopOpen = useTabStore((s) => s.frame.chat)
  const isMobile = useIsMobile()
  const chatFill = useChatFill()
  const mobileChat = useTabStore((s) => s.frame.mobileView === "chat")

  if (chatFill) {
    return (
      <IconButton
        label="Hide chat"
        hint="The chat cannot be hidden while nothing else is open"
        shortcut={KEYS.chat}
        side="bottom"
        aria-pressed={true}
        aria-disabled={true}
        onClick={() => {}}
        className="self-center"
      >
        <PanelRight className="size-4" />
      </IconButton>
    )
  }

  const showing = isMobile ? mobileChat : desktopOpen
  return (
    <IconButton
      label={showing ? "Hide chat" : "Show chat"}
      shortcut={KEYS.chat}
      side="bottom"
      aria-pressed={showing}
      onClick={toggleChat}
      variant={showing ? "ghost" : "muted"}
      className="self-center"
    >
      <PanelRight className="size-4" />
    </IconButton>
  )
}
