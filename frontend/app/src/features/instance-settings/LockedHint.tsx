import { Lock } from "lucide-react"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { SettingField } from "@/lib/api/types"

/** The lock after a control the page cannot change, its tooltip naming the variable that decides. */
export function LockedHint({ field }: { field: SettingField }) {
  const text =
    field.editable === "boot"
      ? `Read at boot from ${field.env_var}`
      : `Set by ${field.env_var} in the environment`
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <span
            role="img"
            tabIndex={0}
            aria-label={`Locked: ${text}`}
            className="text-muted-foreground"
          />
        }
      >
        <Lock className="size-4" />
      </TooltipTrigger>
      <TooltipContent>{text}</TooltipContent>
    </Tooltip>
  )
}
