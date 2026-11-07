/** A compact by-value colour-scale row: label and unit above a gradient bar, the formatted ends beneath. */
import type { FormatValue } from "./LadderLegend"

export function ColormapBar(props: {
  label: string
  unit: string
  min: number
  max: number
  /** A CSS gradient. */
  gradient: string
  format: FormatValue
}) {
  const { label, unit, min, max, gradient, format } = props
  return (
    <div className="flex flex-col gap-0.5">
      <div className="flex items-baseline gap-1 text-2xs text-muted-foreground">
        <span>{label}</span>
        <span>{unit}</span>
      </div>
      <div
        data-slot="colorbar-gradient"
        className="h-2 w-full rounded-full border border-border"
        style={{ background: gradient }}
      />
      <div className="flex justify-between text-2xs text-muted-foreground">
        <span>{format(min, unit)}</span>
        <span>{format(max, unit)}</span>
      </div>
    </div>
  )
}
