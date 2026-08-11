import { ChevronDown, ChevronRight, type LucideIcon } from "lucide-react"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useToolChromeStore } from "@/stores/tool-chrome"
import { errorMessage } from "@/lib/api/client"
import { cn } from "@/lib/utils"

/** Narrow-list building blocks shared by the tools that dock in a side bar. */

/** Collapsible view inside a tool, like Explorer's FOLDERS / OUTLINE / TIMELINE. */
export function Section({ id, title, children }: { id: string; title: string; children: React.ReactNode }) {
  const collapsed = useToolChromeStore((s) => s.collapsed[id])
  const toggle = useToolChromeStore((s) => s.toggleSection)
  const Chevron = collapsed ? ChevronRight : ChevronDown

  return (
    <div className="flex min-h-0 flex-col">
      <button
        onClick={() => toggle(id)}
        aria-expanded={!collapsed}
        className="flex h-[22px] shrink-0 items-center gap-0.5 px-1 text-[11px] font-semibold uppercase tracking-wide hover:bg-list-item-hover"
      >
        <Chevron className="size-4 shrink-0" />
        <span className="truncate">{title}</span>
      </button>
      {!collapsed && <div className="min-h-0">{children}</div>}
    </div>
  )
}

export function Row({
  active,
  onClick,
  onDoubleClick,
  icon,
  label,
  subtitle,
  trailing,
  title,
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
}) {
  return (
    <button
      onClick={onClick}
      onDoubleClick={onDoubleClick}
      title={title}
      className={cn(
        "flex w-full items-center gap-1.5 px-5 text-[13px] hover:bg-list-item-hover",
        subtitle ? "py-0.5" : "h-[22px]",
        active && "bg-accent text-accent-foreground",
      )}
    >
      {icon}
      {subtitle ? (
        <span className="flex min-w-0 flex-col text-left">
          <span className="truncate">{label}</span>
          <span className="truncate text-[11px] text-muted-foreground">{subtitle}</span>
        </span>
      ) : (
        <span className="truncate">{label}</span>
      )}
      {trailing && <span className="ml-auto shrink-0 pl-2">{trailing}</span>}
    </button>
  )
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="px-5 py-2 text-[13px] text-muted-foreground">{children}</div>
}

/** A failed query, so a dead backend never reads as "nothing here yet". */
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
    <div className={cn("flex flex-col items-start gap-1.5 px-5 py-2 text-[13px]", className)}>
      <span className="text-destructive">Could not load: {errorMessage(error)}</span>
      {/* Queries retry once and do not refetch on focus, so without this a blip
          strands the view until the tab is closed and reopened. */}
      {onRetry && (
        <button
          onClick={onRetry}
          className="text-muted-foreground underline underline-offset-2 hover:text-foreground"
        >
          Try again
        </button>
      )}
    </div>
  )
}

export function InfoRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex h-[22px] items-baseline gap-2 px-5 text-[13px]">
      <span className="shrink-0 text-muted-foreground">{label}</span>
      <span className="ml-auto truncate" title={value}>
        {value}
      </span>
    </div>
  )
}

/** Icon button for a dock header's action slot. */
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
