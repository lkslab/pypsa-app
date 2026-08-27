import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { formatDate, formatRelative, formatRelativeDetailed } from "@/lib/format"

/** Timestamp with a tooltip pairing the detailed age with the absolute date. */
export function DateTime({
  value,
  variant = "relative",
}: {
  value: string | null | undefined
  variant?: "relative" | "absolute"
}) {
  if (!value) return <span>—</span>
  const label = variant === "absolute" ? formatDate(value) : formatRelative(value)
  return (
    <Tooltip>
      <TooltipTrigger render={<time dateTime={value}>{label}</time>} />
      <TooltipContent>
        <div className="text-center">
          <div>{formatRelativeDetailed(value)}</div>
          <div>{formatDate(value)}</div>
        </div>
      </TooltipContent>
    </Tooltip>
  )
}
