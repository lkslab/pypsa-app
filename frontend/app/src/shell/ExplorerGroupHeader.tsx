import type { ReactNode } from "react"
import { ChevronDown, ChevronRight } from "lucide-react"
import { ContextMenu, ContextMenuContent, ContextMenuTrigger } from "@/components/ui/context-menu"
import type { RowMenuItem } from "@/workspace"
import { AttentionDot } from "./AttentionDot"
import { RowMenuItems } from "./RowMenuItems"

/** A foldable group's header: a toggle button, with the group's menu on right-click. */
export function ExplorerGroupHeader({
  label,
  icon,
  title,
  folded,
  attention,
  menu,
  onToggle,
}: {
  label: string
  icon?: ReactNode
  title?: string
  folded: boolean
  attention?: boolean
  menu?: RowMenuItem[]
  onToggle: () => void
}) {
  const button = (
    <button
      type="button"
      aria-expanded={!folded}
      title={title}
      onClick={onToggle}
      className="flex h-6 w-full min-w-0 items-center gap-1 px-3 pt-1 text-left text-xs font-medium text-muted-foreground hover:bg-list-item-hover hover:text-foreground"
    >
      {icon}
      <span className="truncate">{label}</span>
      {attention && <AttentionDot />}
      {folded ? (
        <ChevronRight className="ml-auto size-3 shrink-0" />
      ) : (
        <ChevronDown className="ml-auto size-3 shrink-0" />
      )}
    </button>
  )
  if (!menu?.length) return button
  return (
    <ContextMenu>
      <ContextMenuTrigger render={<div />}>{button}</ContextMenuTrigger>
      <ContextMenuContent>
        <RowMenuItems menu={menu} />
      </ContextMenuContent>
    </ContextMenu>
  )
}
