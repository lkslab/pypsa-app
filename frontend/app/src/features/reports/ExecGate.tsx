/** Wraps a run control. With code execution off it renders the control disabled, under a tooltip saying why. */
import type { ReactElement } from "react"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useAuth } from "@/stores/auth"

export function ExecGate({ children }: { children: (disabled: boolean) => ReactElement }) {
  const { execEnabled } = useAuth()
  // One tree either way, so the control never remounts when /version lands.
  // A disabled button fires no pointer events, so the span carries the hover.
  return (
    <Tooltip disabled={execEnabled}>
      <TooltipTrigger render={<span />}>{children(!execEnabled)}</TooltipTrigger>
      <TooltipContent>Code execution is disabled on this deployment</TooltipContent>
    </Tooltip>
  )
}
