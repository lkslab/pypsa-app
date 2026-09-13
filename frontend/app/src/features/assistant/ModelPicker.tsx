import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"

/**
 * The model shown with the composer, session-agnostic. A single configured model
 * renders as a plain label, two or more become a picker. `onChange` gets the raw
 * model string. The default-to-null mapping stays with the caller, so the session
 * follows a later change of the instance default. Nothing renders without a value.
 */
export function ModelPicker({
  value,
  onChange,
  className,
}: {
  value: string | null | undefined
  onChange: (model: string) => void
  className?: string
}) {
  const { agentModels } = useAuth()
  if (!value) return null
  if (agentModels.length < 2)
    return <span className={cn("px-2 text-xs text-muted-foreground", className)}>{value}</span>
  return (
    <Select
      value={value}
      onValueChange={(m) => {
        if (m) onChange(m)
      }}
    >
      <SelectTrigger
        size="sm"
        className={cn(
          "max-w-40 gap-1 border-transparent bg-transparent text-xs shadow-none hover:bg-list-item-hover",
          className,
        )}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {agentModels.map((m) => (
          <SelectItem key={m} value={m}>
            {m}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
