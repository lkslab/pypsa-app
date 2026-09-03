import { Check, X } from "lucide-react"
import { formatNumber } from "@/lib/format"
import { cn } from "@/lib/utils"

/** Carrier identity swatch, shared by table, inspector and map legend. */
export function CarrierSwatch({ color, className }: { color: string; className?: string }) {
  return (
    <span
      className={cn("size-2.5 shrink-0 border border-foreground/10", className)}
      style={{ backgroundColor: color }}
    />
  )
}

/** One component field rendered by dtype: dash, check, carrier swatch or number. */
export function ComponentValue({
  column,
  value,
  dtype,
  colorFor,
}: {
  column: string
  value: unknown
  dtype?: string
  colorFor: (c: string) => string
}) {
  if (value === null || value === undefined || value === "") {
    return <span className="text-muted-foreground/60">–</span>
  }
  if (typeof value === "boolean" || dtype === "bool") {
    return value ? (
      <Check role="img" aria-label="true" className="size-3.5 text-success" />
    ) : (
      <X role="img" aria-label="false" className="size-3.5 text-muted-foreground/50" />
    )
  }
  if (column === "carrier" && typeof value === "string") {
    return (
      <span className="flex items-center gap-1.5">
        <CarrierSwatch color={colorFor(value)} />
        {value}
      </span>
    )
  }
  if (typeof value === "number" || dtype?.startsWith("float") || dtype?.startsWith("int")) {
    return <span className="tabular-nums">{formatNumber(value)}</span>
  }
  return <span className="break-all">{String(value)}</span>
}
