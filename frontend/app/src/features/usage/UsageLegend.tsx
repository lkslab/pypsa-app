import type { CSSProperties } from "react"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { useIsDark } from "@/lib/theme"
import { useMoney } from "@/lib/use-money"
import { formatQuantity, meterColor, meterLabel, METERS, type MeterTotal } from "./meters"

/** One swatch per meter with its label, amount and quantity, in the chart's stacking order. */
export function UsageLegend({ meters }: { meters: readonly MeterTotal[] }) {
  const money = useMoney()
  const theme = chartTheme(useIsDark())
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
      {METERS.map((meter) => meters.find((m) => m.meter === meter))
        .filter((m): m is MeterTotal => m !== undefined)
        .map((m) => (
          <li key={m.meter} className="flex items-center gap-1.5 tabular-nums">
            <span
              aria-hidden
              className="size-2 rounded-sm bg-(--swatch)"
              style={{ "--swatch": meterColor(m.meter, theme) } as CSSProperties}
            />
            <span>{meterLabel(m.meter)}</span>
            <span className="text-muted-foreground">
              {money(m.amount)} · {formatQuantity(m.quantity, m.unit)}
            </span>
          </li>
        ))}
    </ul>
  )
}
