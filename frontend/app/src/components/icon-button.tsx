import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"

/**
 * Every icon-only button in the app. The label is required because an icon
 * alone names nothing: it becomes the accessible name and the tooltip text in
 * one go, so the two can never drift apart. `shortcut` is for the handful of
 * buttons bound in `lib/keys.ts`.
 *
 * Composes as a Base UI trigger — `<DropdownMenuTrigger render={<IconButton …/>}>`
 * puts the tooltip on the menu button itself.
 */
export function IconButton({
  label,
  shortcut,
  side,
  variant = "ghost",
  size = "icon-sm",
  children,
  ...button
}: {
  label: string
  shortcut?: string
  side?: "top" | "bottom" | "left" | "right"
} & React.ComponentProps<typeof Button>) {
  return (
    <Tooltip>
      <TooltipTrigger render={<Button aria-label={label} variant={variant} size={size} {...button} />}>
        {children}
      </TooltipTrigger>
      <TooltipContent side={side}>
        {label}
        {shortcut && <Kbd className="ml-1.5">{shortcut}</Kbd>}
      </TooltipContent>
    </Tooltip>
  )
}
