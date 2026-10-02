import type { ComponentProps, FocusEvent } from "react"
import { MoreHorizontal, Pin, type LucideIcon } from "lucide-react"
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

// The last input modality, tracked document-wide: a pointer or touch press focuses a row
// without it being a keyboard focus, and a drag-out release leaves no row-local state behind.
// (`:focus-visible` would say the same, but jsdom never matches it.)
let keyboardModality = true
if (typeof document !== "undefined") {
  document.addEventListener("pointerdown", () => (keyboardModality = false), true)
  document.addEventListener("keydown", () => (keyboardModality = true), true)
}

/** Row plus a hover trailing button and right-click context menu over the same items. */
export function ExplorerRow({
  menu,
  trailing,
  pin,
  onLinkEnter,
  onLinkLeave,
  onLinkFocus,
  onLinkBlur,
  ...row
}: Omit<ComponentProps<typeof Row>, "onPointerEnter" | "onPointerLeave" | "onFocus" | "onBlur"> & {
  menu?: RowMenuItem[]
  /** A pin toggle, revealed on hover or focus and always visible while pinned. */
  pin?: { pinned: boolean; onToggle: () => void }
  onLinkEnter?: () => void
  onLinkLeave?: () => void
  onLinkFocus?: () => void
  onLinkBlur?: () => void
}) {
  const linkProps = {
    onPointerEnter: onLinkEnter,
    onPointerLeave: onLinkLeave,
    // Only keyboard focus is a link source: the pointer already drives hover, and a
    // click- or tap-focus would outlive the pointer leaving.
    onFocus: () => {
      if (keyboardModality) onLinkFocus?.()
    },
    // Focus moving to a child of the row, like its actions button, is still the same row.
    onBlur: (e: FocusEvent<HTMLElement>) => {
      if (!e.currentTarget.contains(e.relatedTarget)) onLinkBlur?.()
    },
  }
  const pinButton = pin && (
    <span
      className={cn(
        "flex",
        // Unpinned, it takes no room at rest, so the label keeps the width it had before pins.
        !pin.pinned && "hidden group-hover/row:flex group-focus-within/row:flex",
      )}
    >
      <IconButton
      label={pin.pinned ? "Unpin" : "Pin"}
      size="icon-xs"
      aria-pressed={pin.pinned}
      onClick={(e) => {
        e.stopPropagation()
        pin.onToggle()
      }}
      onKeyDown={(e) => e.stopPropagation()}
    >
      <Pin className={cn("size-3.5", pin.pinned && "fill-current")} />
    </IconButton>
    </span>
  )
  const withPin = (
    <>
      {trailing}
      {pinButton}
    </>
  )
  const rowClass = cn("group/row", row.className)
  if (!menu?.length) return <Row {...linkProps} {...row} className={rowClass} trailing={withPin} />
  return (
    <ContextMenu>
      <ContextMenuTrigger render={<div />}>
        <Row
          {...linkProps}
          {...row}
          className={rowClass}
          trailing={
            <>
              {withPin}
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
