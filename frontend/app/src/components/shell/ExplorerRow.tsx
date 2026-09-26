import type { ComponentProps } from "react"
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
export function ExplorerRow({ menu, trailing, ...row }: ComponentProps<typeof Row> & { menu?: RowMenuItem[] }) {
  if (!menu?.length) return <Row trailing={trailing} {...row} />
  return (
    <ContextMenu>
      <ContextMenuTrigger render={<div />}>
        <Row
          {...row}
          className={cn("group/row", row.className)}
          trailing={
            <>
              {trailing}
              {/* React events bubble through the menu's portal, so a click or
                  key anywhere in it would otherwise reach the row and open it.
                  Hidden until the row is hovered, focused into, or its menu open. */}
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
