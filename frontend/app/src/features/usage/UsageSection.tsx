import { useState } from "react"
import { ChevronRight } from "lucide-react"
import { Link } from "react-router"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { useMeUsage, useMeWallet } from "@/lib/api/queries"
import type { MeUsageResponse, MeWalletResponse, MeterUsage } from "@/lib/api/types"
import { useMoney } from "@/lib/use-money"
import { cn } from "@/lib/utils"
import { DailyUsageChart } from "./DailyUsageChart"
import { MonthNavigator } from "./MonthNavigator"
import { formatQuantity, meterLabel, METERS } from "./meters"
import { currentUtcMonth } from "./month"
import { NoPrices } from "./NoPrices"
import { UsageLegend } from "./UsageLegend"
import { balanceTone, BALANCE_TONE_CLASS } from "./tone"

const topUpDate = (iso: string) =>
  new Date(iso).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  })

function BalanceLine({ wallet }: { wallet: MeWalletResponse }) {
  const money = useMoney()
  const { balance, monthly_credit: credit, next_top_up: topUp, hard_limit: hard } = wallet
  const rest = [
    credit != null && `Monthly credit ${money(credit)}`,
    topUp && `next top-up ${topUpDate(topUp)}`,
    hard != null && (hard ? "hard limit" : "soft limit"),
  ].filter(Boolean)
  return (
    <p className="text-sm text-muted-foreground tabular-nums">
      {balance != null && (
        <span
          className={cn("font-medium", BALANCE_TONE_CLASS[balanceTone(balance, credit ?? null)])}
        >
          Balance {money(balance)}
        </span>
      )}
      {balance != null && rest.length > 0 && " · "}
      {rest.join(" · ")}
    </p>
  )
}

function MeterRows({ usage, priced }: { usage: MeterUsage; priced: boolean }) {
  const money = useMoney()
  const expandable = usage.resources.length > 1
  const label = meterLabel(usage.meter)
  const row = (
    <>
      <TableCell className="font-medium">
        {expandable ? (
          <CollapsibleTrigger className="group flex max-w-full items-center gap-1 text-left">
            <ChevronRight className="size-4 shrink-0 transition-transform group-aria-expanded:rotate-90" />
            <span className="truncate">{label}</span>
          </CollapsibleTrigger>
        ) : (
          <span className="block truncate pl-5">{label}</span>
        )}
      </TableCell>
      <TableCell className="text-right tabular-nums">
        {formatQuantity(usage.quantity, usage.unit)}
      </TableCell>
      {priced && <TableCell className="text-right tabular-nums">{money(usage.amount)}</TableCell>}
    </>
  )
  return (
    <Collapsible render={<TableBody />}>
      <TableRow>{row}</TableRow>
      {expandable &&
        usage.resources.map((r) => (
          <CollapsibleContent key={r.resource ?? ""} render={<TableRow />}>
            <TableCell
              className="truncate pl-9 text-muted-foreground"
              title={r.resource ?? "Other"}
            >
              {r.resource ?? "Other"}
            </TableCell>
            <TableCell className="text-right tabular-nums text-muted-foreground">
              {formatQuantity(r.quantity, r.unit)}
            </TableCell>
            {priced && (
              <TableCell className="text-right tabular-nums text-muted-foreground">
                {money(r.amount)}
              </TableCell>
            )}
          </CollapsibleContent>
        ))}
    </Collapsible>
  )
}

function Breakdown({ usage }: { usage: MeUsageResponse }) {
  const ordered = METERS.flatMap((meter) => usage.meters.filter((m) => m.meter === meter))
  return (
    <Table className="table-fixed">
      <TableHeader>
        <TableRow>
          <TableHead>Meter</TableHead>
          <TableHead className="w-28 text-right">Used</TableHead>
          {usage.priced && <TableHead className="w-24 text-right">Amount</TableHead>}
        </TableRow>
      </TableHeader>
      {ordered.map((m) => (
        <MeterRows key={m.meter} usage={m} priced={usage.priced} />
      ))}
    </Table>
  )
}

function Projects({ usage }: { usage: MeUsageResponse }) {
  const money = useMoney()
  const projects = usage.projects.filter((p) => p.project_id !== null)
  if (projects.length === 0) return null
  return (
    <p className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
      <span className="text-muted-foreground">By project:</span>
      {projects.map((p) => (
        <Link
          key={p.project_id}
          to={`/projects/${p.project_id}`}
          className="tabular-nums underline-offset-4 hover:underline"
        >
          {[
            p.project_name ?? "Project",
            usage.priced && money(p.amount),
            `${p.runs} ${p.runs === 1 ? "run" : "runs"}`,
            `${p.sessions} ${p.sessions === 1 ? "session" : "sessions"}`,
          ]
            .filter(Boolean)
            .join(" · ")}
        </Link>
      ))}
    </p>
  )
}

/** The signed-in user's usage for one calendar month, with the balance line when billing is on. */
export function UsageSection() {
  const [month, setMonth] = useState<string | null>(null)
  const money = useMoney()
  const usage = useMeUsage(month).data
  const wallet = useMeWallet().data
  const selected = month ?? currentUtcMonth()
  const total = usage
    ? usage.priced
      ? money(usage.total)
      : usage.meters.map((m) => formatQuantity(m.quantity, m.unit)).join(" · ")
    : undefined
  return (
    <div className="flex flex-col gap-4">
      <MonthNavigator
        month={selected}
        firstMonth={usage?.first_month ?? null}
        onChange={setMonth}
        total={total}
      />
      {wallet?.gating && <BalanceLine wallet={wallet} />}
      {usage &&
        (usage.meters.length === 0 ? (
          <p className="text-sm text-muted-foreground">No usage in this month.</p>
        ) : (
          <>
            {usage.priced ? (
              <>
                <DailyUsageChart
                  daily={usage.daily}
                  month={usage.month}
                  currency={usage.currency}
                />
                <UsageLegend meters={usage.meters} />
              </>
            ) : (
              <NoPrices />
            )}
            <Breakdown usage={usage} />
            <Projects usage={usage} />
          </>
        ))}
    </div>
  )
}
