import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"

/**
 * Icon-only button. `label` is the accessible name and the tooltip text, and
 * `shortcut` renders keys bound in `lib/keys.ts`. Composes as a Base UI
 * trigger, e.g. `<DropdownMenuTrigger render={<IconButton .../>}>`.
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
