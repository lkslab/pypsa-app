import { compactTokens, formatNumber } from "@/lib/format"
import type { DailyUsage, Meter } from "@/lib/api/types"
import type { ChartTheme } from "@/lib/registry/chart-tokens"

/** The meters in the order the chart stacks and the tables list them. */
export const METERS: readonly Meter[] = ["llm", "compute", "exec"]

const LABELS: Record<Meter, string> = {
  llm: "Assistant",
  compute: "Compute",
  exec: "Tool calls",
}

/** A meter's fixed colour by its place in `METERS`, so it does not shift with which meters have rows. */
export const meterColor = (meter: Meter, theme: Pick<ChartTheme, "categorical">): string =>
  theme.categorical[METERS.indexOf(meter)]

export const meterLabel = (meter: Meter): string => LABELS[meter]

/** A raw ledger quantity as people read it: tokens compact, core-seconds as core-hours. */
export function formatQuantity(quantity: number, unit: string | null): string {
  if (unit === "token") return `${compactTokens(quantity)} tokens`
  if (unit === "core_second") return `${(quantity / 3600).toFixed(1)} core-h`
  return unit ? `${formatNumber(quantity)} ${unit}` : formatNumber(quantity)
}

/** The ledger unit each meter records in. */
const UNITS: Record<Meter, string> = {
  llm: "token",
  compute: "core_second",
  exec: "core_second",
}

export type MeterTotal = {
  meter: Meter
  amount: number
  quantity: number
  unit: string | null
}

/** Per-meter totals summed from the daily rows, for payloads that carry no per-meter summary. */
export function totalsFromDaily(daily: readonly DailyUsage[]): MeterTotal[] {
  const sums = new Map<Meter, MeterTotal>()
  for (const d of daily) {
    const cur = sums.get(d.meter) ?? {
      meter: d.meter,
      amount: 0,
      quantity: 0,
      unit: UNITS[d.meter],
    }
    cur.amount += d.amount
    cur.quantity += d.quantity
    sums.set(d.meter, cur)
  }
  return [...sums.values()]
}
