import { MoreHorizontal, Wallet } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Card } from "@/components/ui/card"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { IconButton } from "@/components/icon-button"
import {
  BALANCE_TONE_CLASS,
  DailyUsageChart,
  METERS,
  MonthNavigator,
  NoPrices,
  UsageLegend,
  balanceTone,
  currentUtcMonth,
  meterLabel,
  totalsFromDaily,
} from "@/features/usage"
import { useAdminUsage } from "@/lib/api/queries"
import { useMoney } from "@/lib/use-money"
import { cn } from "@/lib/utils"
import { showDialog } from "@/stores/dialogs"
import { useState } from "react"

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="text-2xl font-semibold tabular-nums">{value}</span>
    </div>
  )
}

/** Every user's usage for one calendar month: totals, the daily chart and a per-user table. */
export function UsageTab() {
  const [month, setMonth] = useState<string | null>(null)
  const money = useMoney()
  const usage = useAdminUsage(month).data
  const selected = month ?? currentUtcMonth()
  const users = usage ? [...usage.users].sort((a, b) => b.total - a.total) : []
  const meters = usage ? METERS.filter((m) => usage.users.some((u) => m in u.by_meter)) : []
  return (
    <div className="flex flex-col gap-4 px-3 py-2">
      <MonthNavigator
        month={selected}
        firstMonth={usage?.first_month ?? null}
        onChange={setMonth}
      />
      {usage && (
        <>
          <div className="grid grid-cols-2 gap-6">
            <Metric label="Spent, all users" value={money(usage.total)} />
            <Metric label="Outstanding credit" value={money(usage.outstanding_credit)} />
          </div>
          {usage.priced ? (
            <>
              <DailyUsageChart daily={usage.daily} month={usage.month} currency={usage.currency} />
              <UsageLegend meters={totalsFromDaily(usage.daily)} />
            </>
          ) : (
            <NoPrices />
          )}
          <Card className="gap-0 py-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>User</TableHead>
                  <TableHead className="text-right">Balance</TableHead>
                  <TableHead className="text-right">Monthly credit</TableHead>
                  {meters.map((m) => (
                    <TableHead key={m} className="hidden text-right md:table-cell">
                      {meterLabel(m)}
                    </TableHead>
                  ))}
                  <TableHead className="text-right">Spent</TableHead>
                  <TableHead className="w-10" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {users.map((u) => (
                  <TableRow key={u.user_id}>
                    <TableCell className="font-medium">{u.username}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      <span
                        className={cn(BALANCE_TONE_CLASS[balanceTone(u.balance, u.monthly_credit)])}
                      >
                        {money(u.balance)}
                      </span>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {u.monthly_credit === null ? (
                        <Badge variant="muted">none</Badge>
                      ) : (
                        money(u.monthly_credit)
                      )}
                    </TableCell>
                    {meters.map((m) => (
                      <TableCell key={m} className="hidden text-right tabular-nums md:table-cell">
                        {money(u.by_meter[m] ?? 0)}
                      </TableCell>
                    ))}
                    <TableCell className="text-right tabular-nums">{money(u.total)}</TableCell>
                    <TableCell>
                      <DropdownMenu>
                        <DropdownMenuTrigger
                          render={
                            <IconButton label="User actions" size="icon" className="size-7" />
                          }
                        >
                          <MoreHorizontal className="size-4" />
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          <DropdownMenuItem
                            onClick={() =>
                              showDialog({
                                kind: "user-wallet",
                                id: u.user_id,
                                label: u.username,
                              })
                            }
                          >
                            <Wallet className="size-4" />
                            Wallet
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Card>
        </>
      )}
    </div>
  )
}
