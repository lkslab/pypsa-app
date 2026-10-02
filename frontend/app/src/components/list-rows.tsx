import type { LucideIcon } from "lucide-react"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Item, ItemActions, ItemContent, ItemMedia } from "@/components/ui/item"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { errorMessage } from "@/lib/api/client"
import { cn } from "@/lib/utils"

/** Narrow-list building blocks shared by the workspace's side panels. */

export function Row({
  active,
  onClick,
  onDoubleClick,
  icon,
  label,
  subtitle,
  trailing,
  title,
  role = "button",
  ariaSelected,
  ariaExpanded,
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
  icon?: React.ReactNode
  label: React.ReactNode
  /** Second, muted line. Without one the row keeps its single-line height. */
  subtitle?: React.ReactNode
  trailing?: React.ReactNode
  title?: string
  /** Overrides the default "button" role, e.g. "option" inside a listbox. */
  role?: string
  ariaSelected?: boolean
  /** For a row that folds content under it. */
  ariaExpanded?: boolean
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
    // invalid inside a real <button>. onKeyDown restores native-button Enter/Space activation.
    <Item
      size="xs"
      role={role}
      // An "option" row's focus belongs to its listbox container, not the row itself.
      tabIndex={role === "option" || disabled ? -1 : 0}
      onClick={disabled ? undefined : onClick}
      onDoubleClick={disabled ? undefined : onDoubleClick}
      onKeyDown={(e) => {
        if (disabled) return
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
      aria-expanded={ariaExpanded}
      aria-disabled={disabled || undefined}
      className={cn(
        "w-full flex-nowrap gap-1.5 rounded-none border-0 px-5 py-0 text-panel",
        !disabled && "hover:bg-list-item-hover",
        subtitle ? "py-0.5" : "h-6",
        active && "bg-accent text-accent-foreground",
        link === "fill" && !active && "bg-list-item-hover",
        link === "fade" && "opacity-45",
        disabled && "opacity-50",
        className,
      )}
    >
      {icon && <ItemMedia className="shrink-0">{icon}</ItemMedia>}
      <ItemContent className="min-w-0 gap-0">
        <span className="truncate">{label}</span>
        {subtitle && <span className="truncate text-2xs text-muted-foreground">{subtitle}</span>}
      </ItemContent>
      {trailing && <ItemActions className="shrink-0 pl-2">{trailing}</ItemActions>}
    </Item>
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
      <AlertTitle>Could not load: {errorMessage(error)}</AlertTitle>
      {/* Queries retry once and do not refetch on focus, so without this a blip
          strands the view until the tab is closed and reopened. */}
      {onRetry && (
        <AlertDescription className="mt-1.5">
          <Button variant="outline" size="sm" onClick={onRetry}>
            Try again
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
