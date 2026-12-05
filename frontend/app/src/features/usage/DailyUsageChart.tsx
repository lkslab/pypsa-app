import { useMemo } from "react"
import { EChart } from "@/components/chart"
import { chartPalette } from "@/features/charts"
import type { DailyUsage } from "@/lib/api/types"
import { useIsDark } from "@/lib/theme"
import { dailyUsageOption } from "./daily-option"

const NO_PAYLOAD = { carriers: {}, networks: [] }

/** The month's daily spend as bars stacked by meter. */
export function DailyUsageChart({
  daily,
  month,
  currency,
}: {
  daily: DailyUsage[]
  month: string
  currency: string
}) {
  const isDark = useIsDark()
  const option = useMemo(
    () => dailyUsageOption(daily, month, currency, chartPalette(NO_PAYLOAD, isDark)),
    [daily, month, currency, isDark],
  )
  return (
    <div className="h-48 w-full">
      <EChart option={option} />
    </div>
  )
}
