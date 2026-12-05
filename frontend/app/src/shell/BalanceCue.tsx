import { useQuery } from "@tanstack/react-query"
import { Wallet } from "lucide-react"
import { SidebarMenuButton, SidebarMenuItem } from "@/components/ui/sidebar"
import { BALANCE_TONE_CLASS, balanceTone } from "@/features/usage"
import { meWalletQuery } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { useMoney } from "@/lib/use-money"
import { useAuth } from "@/stores/auth"
import { openSettings } from "@/stores/dialogs"

/** The wallet balance in the sidebar footer, shown only when billing gates runs. */
export function BalanceCue() {
  const billing = useAuth().version?.billing === true
  const money = useMoney()
  const { data } = useQuery({ ...meWalletQuery(), enabled: billing, retry: false })
  if (!billing || !data || !data.gating || data.balance == null) return null

  const tone = BALANCE_TONE_CLASS[balanceTone(data.balance, data.monthly_credit ?? null)]
  const amount = money(data.balance)
  const label = data.balance <= 0 ? "Out of credit" : `Balance · ${amount}`
  return (
    <SidebarMenuItem>
      <SidebarMenuButton tooltip={label} onClick={() => openSettings("usage")}>
        <Wallet className={cn("size-4", tone)} />
        <span className={cn("tabular-nums", tone)}>{label}</span>
      </SidebarMenuButton>
    </SidebarMenuItem>
  )
}
