import { MoreHorizontal, type LucideIcon } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Item, ItemActions, ItemContent, ItemMedia } from "@/components/ui/item"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"

/** Narrow-list building blocks shared by the workspace's side panels. */

export function Row({
  active,
  onClick,
  onDoubleClick,
  leading,
  icon,
  label,
  subtitle,
  trailing,
  menu,
  title,
  role = "button",
  expanded,
  ariaSelected,
  disabled,
  className,
  link,
  onPointerEnter,
  onPointerLeave,
  onPointerDown,
  onPointerUp,
  onPointerCancel,
  onFocus,
  onBlur,
}: {
  active?: boolean
  onClick?: () => void
  onDoubleClick?: () => void
  /** Rendered before the icon, e.g. a folder's chevron or a spacer of its width. */
  leading?: React.ReactNode
  icon?: React.ReactNode
  label: React.ReactNode
  /** Second, muted line. Without one the row keeps its single-line height. */
  subtitle?: React.ReactNode
  trailing?: React.ReactNode
  /**
   * The row's actions menu, behind an `icon-xs` trigger after `trailing`. With
   * `reveal` the trigger shows only on hover or focus, and while its menu is open.
   */
  menu?: { label: string; content: React.ReactNode; reveal?: boolean }
  title?: string
  /** Overrides the default "button" role, e.g. "option" inside a listbox. */
  role?: string
  ariaSelected?: boolean
  /** Sets `aria-expanded`, for a row that discloses content such as a folder. */
  expanded?: boolean
  /** Greys the row out and drops its click handlers, e.g. an unpickable file. */
  disabled?: boolean
  className?: string
  /** Cross-link highlight: "fill" for a linked row, "fade" for an unlinked one in a linked section. */
  link?: "fill" | "fade"
  onPointerEnter?: () => void
  onPointerLeave?: () => void
  onPointerDown?: () => void
  onPointerUp?: () => void
  onPointerCancel?: () => void
  onFocus?: () => void
  onBlur?: (e: React.FocusEvent<HTMLElement>) => void
}) {
  return (
    // A div with role="button" by default, since the Item slots below are divs and
    // invalid inside a real <button>. onKeyDown restores native-button Enter/Space activation,
    // but only for keys pressed on the row itself: a control in a slot handles its own keys.
    <Item
      size="xs"
      role={role}
      // An "option" row's focus belongs to its listbox container, not the row itself.
      tabIndex={role === "option" || disabled ? -1 : 0}
      onClick={disabled ? undefined : onClick}
      onDoubleClick={disabled ? undefined : onDoubleClick}
      onKeyDown={(e) => {
        if (disabled || e.target !== e.currentTarget) return
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault()
          onClick?.()
        }
      }}
      title={title}
      data-link={link}
      onPointerEnter={onPointerEnter}
      onPointerLeave={onPointerLeave}
      onPointerDown={onPointerDown}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerCancel}
      onFocus={onFocus}
      onBlur={onBlur}
      // A colour change alone says nothing to a screen reader.
      aria-current={role === "button" && active ? "true" : undefined}
      aria-selected={ariaSelected}
      aria-expanded={expanded}
      aria-disabled={disabled || undefined}
      className={cn(
        "w-full flex-nowrap gap-1.5 rounded-none border-0 px-5 py-0 text-panel focus-visible:ring-2 focus-visible:ring-inset",
        !disabled && "hover:bg-list-item-hover",
        subtitle ? "py-0.5" : "h-6",
        active && "bg-accent text-accent-foreground",
        link === "fill" && !active && "bg-list-item-hover",
        link === "fade" && "opacity-45",
        disabled && "opacity-50",
        menu?.reveal && "group/row",
        className,
      )}
    >
      {leading && (
        <span data-slot="row-leading" className="flex shrink-0">
          {leading}
        </span>
      )}
      {icon && <ItemMedia className="shrink-0">{icon}</ItemMedia>}
      <ItemContent className="min-w-0 gap-0">
        <span className="truncate">{label}</span>
        {subtitle && <span className="truncate text-2xs text-muted-foreground">{subtitle}</span>}
      </ItemContent>
      {(trailing || menu) && (
        <ItemActions className="shrink-0 pl-2">
          {trailing}
          {menu && <RowMenu {...menu} />}
        </ItemActions>
      )}
    </Item>
  )
}

function RowMenu({ label, content, reveal }: NonNullable<Parameters<typeof Row>[0]["menu"]>) {
  return (
    // React events bubble out of the menu's portal, and Enter or a click would activate the row.
    <span
      data-slot="row-menu"
      data-reveal={reveal || undefined}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
      className={cn(
        "flex",
        reveal &&
          "opacity-0 group-hover/row:opacity-100 focus-within:opacity-100 has-[[data-popup-open]]:opacity-100",
      )}
    >
      <DropdownMenu>
        <DropdownMenuTrigger render={<IconButton label={label} size="icon-xs" />}>
          <MoreHorizontal className="size-3.5" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">{content}</DropdownMenuContent>
      </DropdownMenu>
    </span>
  )
}

export function EmptyList({ children }: { children: React.ReactNode }) {
  return <div className="px-5 py-2 text-panel text-muted-foreground">{children}</div>
}

/**
 * A failed query, so a dead backend never reads as "nothing here yet". Padded
 * for a panel, so a page caller passes `rounded-lg border p-6`.
 */
export function ErrorState({
  error,
  className,
  onRetry,
}: {
  error: unknown
  className?: string
  onRetry?: () => void
}) {
  return (
    <Alert
      variant="destructive"
      className={cn("gap-1.5 rounded-none border-0 px-5 py-2 text-panel", className)}
    >
      <AlertTitle>{error instanceof Error ? error.message : String(error)}</AlertTitle>
      {/* Reads do not refetch on focus, so without this a blip strands the view. */}
      {onRetry && (
        <AlertDescription className="mt-1.5">
          <Button variant="outline" size="sm" onClick={onRetry}>
            Retry
          </Button>
        </AlertDescription>
      )}
    </Alert>
  )
}

export function InfoRow({ label, value }: { label: string; value: string }) {
  return (
    <Item
      size="xs"
      className="h-6 flex-nowrap items-baseline gap-2 rounded-none border-0 px-5 py-0 text-panel"
    >
      <span className="shrink-0 text-muted-foreground">{label}</span>
      <span className="ml-auto truncate" title={value}>
        {value}
      </span>
    </Item>
  )
}

/** Icon button for a panel header's action slot. */
export function TitleAction({
  label,
  icon: Icon,
  onClick,
  disabled,
}: {
  label: string
  icon: LucideIcon
  onClick: () => void
  disabled?: boolean
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <button
            aria-label={label}
            onClick={onClick}
            disabled={disabled}
            className="flex size-6 items-center justify-center rounded-sm text-muted-foreground hover:bg-list-item-hover hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
          />
        }
      >
        <Icon className="size-4" />
      </TooltipTrigger>
      <TooltipContent side="bottom">{label}</TooltipContent>
    </Tooltip>
  )
}
