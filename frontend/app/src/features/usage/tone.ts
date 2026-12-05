export type BalanceTone = "muted" | "warning" | "destructive"

const WARN_BELOW = 0.1

/** Destructive at or below zero, warning under 10% of the monthly credit, muted otherwise. */
export function balanceTone(balance: number, monthlyCredit: number | null): BalanceTone {
  if (balance <= 0) return "destructive"
  if (monthlyCredit !== null && monthlyCredit > 0 && balance < monthlyCredit * WARN_BELOW)
    return "warning"
  return "muted"
}

export const BALANCE_TONE_CLASS: Record<BalanceTone, string> = {
  muted: "text-muted-foreground",
  warning: "text-warning",
  destructive: "text-destructive",
}
