import type { ReactNode } from "react"
import { ChevronLeft, ChevronRight } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { currentUtcMonth } from "./month"

const MONTH_NAMES = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
]

function shift(month: string, delta: number): string {
  const [year, m] = month.split("-").map(Number)
  const index = year * 12 + (m - 1) + delta
  return `${Math.floor(index / 12)}-${String((index % 12) + 1).padStart(2, "0")}`
}

function label(month: string): string {
  const [year, m] = month.split("-").map(Number)
  return `${MONTH_NAMES[m - 1]} ${year}`
}

/** Previous and next over calendar months (UTC). */
export function MonthNavigator({
  month,
  firstMonth,
  onChange,
  total,
}: {
  month: string
  firstMonth: string | null
  onChange: (month: string) => void
  total?: ReactNode
}) {
  const current = currentUtcMonth()
  const floor = firstMonth ?? current
  return (
    <div className="flex items-center gap-1">
      <IconButton
        label="Previous month"
        disabled={month <= floor}
        onClick={() => onChange(shift(month, -1))}
      >
        <ChevronLeft />
      </IconButton>
      <span className="min-w-32 text-center text-sm font-medium">{label(month)}</span>
      <IconButton
        label="Next month"
        disabled={month >= current}
        onClick={() => onChange(shift(month, 1))}
      >
        <ChevronRight />
      </IconButton>
      {total !== undefined && (
        <span className="ml-auto text-sm font-medium tabular-nums">{total}</span>
      )}
    </div>
  )
}
