import type { ComponentProps, FocusEvent } from "react"
import { Pin } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Row } from "@/components/list-rows"
import { ContextMenu, ContextMenuContent, ContextMenuTrigger } from "@/components/ui/context-menu"
import { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import { UnseenDot } from "@/components/unseen-dot"
import { cn } from "@/lib/utils"
import type { RowMenuItem } from "@/workspace"
import { AttentionDot } from "./AttentionDot"
import { RowMenuItems } from "./RowMenuItems"

// The last input modality, tracked document-wide: a pointer or touch press focuses a row
// without it being a keyboard focus, and a drag-out release leaves no row-local state behind.
// (`:focus-visible` would say the same, but jsdom never matches it.)
let keyboardModality = true
if (typeof document !== "undefined") {
  document.addEventListener("pointerdown", () => (keyboardModality = false), true)
  document.addEventListener("keydown", () => (keyboardModality = true), true)
}

/** Row plus a hover-revealed row menu and right-click context menu over the same items. */
export function ExplorerRow({
  menu,
  trailing,
  pin,
  attention,
  unseen,
  onLinkEnter,
  onLinkLeave,
  onLinkFocus,
  onLinkBlur,
  ...row
}: Omit<
  ComponentProps<typeof Row>,
  "onPointerEnter" | "onPointerLeave" | "onFocus" | "onBlur" | "menu"
> & {
  menu?: RowMenuItem[]
  /** A pin toggle, revealed on hover or focus and always visible while pinned. */
  pin?: { pinned: boolean; onToggle: () => void }
  attention?: boolean
  /** Attention labels, one dot each. */
  unseen?: readonly string[]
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
      {attention && <AttentionDot />}
      {unseen?.map((label) => (
        <UnseenDot key={label} label={label} />
      ))}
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
          trailing={withPin}
          menu={{
            label: "Row actions",
            reveal: true,
            content: menu.map((item) => (
              <DropdownMenuItem
                key={item.label}
                variant={item.destructive ? "destructive" : "default"}
                onClick={item.onSelect}
              >
                <item.icon className="size-4" />
                {item.label}
              </DropdownMenuItem>
            )),
          }}
        />
      </ContextMenuTrigger>
      <ContextMenuContent>
        <RowMenuItems menu={menu} />
      </ContextMenuContent>
    </ContextMenu>
  )
}
