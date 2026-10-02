import { useRef, type ComponentProps, type FocusEvent } from "react"
import { MoreHorizontal, type LucideIcon } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Row } from "@/components/list-rows"
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuTrigger } from "@/components/ui/context-menu"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { cn } from "@/lib/utils"

export interface RowMenuItem {
  label: string
  icon: LucideIcon
  destructive?: boolean
  onSelect: () => void
}

/** Row plus a hover trailing button and right-click context menu over the same items. */
export function ExplorerRow({
  menu,
  trailing,
  onLinkEnter,
  onLinkLeave,
  onLinkFocus,
  onLinkBlur,
  ...row
}: Omit<ComponentProps<typeof Row>, "onPointerEnter" | "onPointerLeave" | "onPointerDown" | "onPointerUp" | "onPointerCancel" | "onFocus" | "onBlur"> & {
  menu?: RowMenuItem[]
  onLinkEnter?: () => void
  onLinkLeave?: () => void
  onLinkFocus?: () => void
  onLinkBlur?: () => void
}) {
  // A click focuses the row too, but only keyboard focus is a link source: the pointer
  // already drives hover, and a click-focus would outlive the pointer leaving.
  const pointerDown = useRef(false)
  const linkProps = {
    onPointerEnter: onLinkEnter,
    onPointerLeave: onLinkLeave,
    onPointerDown: () => {
      pointerDown.current = true
    },
    onPointerUp: () => {
      pointerDown.current = false
    },
    onPointerCancel: () => {
      pointerDown.current = false
    },
    onFocus: () => {
      if (!pointerDown.current) onLinkFocus?.()
    },
    // Focus moving to a child of the row, like its actions button, is still the same row.
    onBlur: (e: FocusEvent<HTMLElement>) => {
      if (!e.currentTarget.contains(e.relatedTarget)) onLinkBlur?.()
    },
  }
  if (!menu?.length) return <Row trailing={trailing} {...linkProps} {...row} />
  return (
    <ContextMenu>
      <ContextMenuTrigger render={<div />}>
        <Row
          {...linkProps}
          {...row}
          className={cn("group/row", row.className)}
          trailing={
            <>
              {trailing}
              {/* React events bubble out of the menu's portal and would open the row. */}
              <span
                onClick={(e) => e.stopPropagation()}
                onKeyDown={(e) => e.stopPropagation()}
                className="flex opacity-0 group-hover/row:opacity-100 focus-within:opacity-100 has-[[data-popup-open]]:opacity-100"
              >
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={<IconButton label="Row actions" size="icon-xs" />}
                  >
                    <MoreHorizontal className="size-3.5" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {menu.map((item) => (
                      <DropdownMenuItem
                        key={item.label}
                        variant={item.destructive ? "destructive" : "default"}
                        onClick={item.onSelect}
                      >
                        <item.icon className="size-4" />
                        {item.label}
                      </DropdownMenuItem>
                    ))}
                  </DropdownMenuContent>
                </DropdownMenu>
              </span>
            </>
          }
        />
      </ContextMenuTrigger>
      <ContextMenuContent>
        {menu.map((item) => (
          <ContextMenuItem
            key={item.label}
            variant={item.destructive ? "destructive" : "default"}
            onClick={item.onSelect}
          >
            <item.icon className="size-4" />
            {item.label}
          </ContextMenuItem>
        ))}
      </ContextMenuContent>
    </ContextMenu>
  )
}
