import { PanelBottom, PanelLeft, PanelRight, Search } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useAuth } from "@/stores/auth"
import { useNetwork } from "@/lib/api/queries"
import { KEYS } from "@/lib/keys"
import { usePaletteStore } from "@/stores/palette"
import { useFocusedNetworkId } from "@/stores/tabs"
import { toggleDock, useToolCtx } from "@/tools/registry"
import { useDockVisible } from "./Dock"
import { cn } from "@/lib/utils"

function LayoutControl({
  icon: Icon,
  label,
  shortcut,
  open,
  onToggle,
}: {
  icon: typeof PanelLeft
  label: string
  shortcut: string
  open: boolean
  onToggle: () => void
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <button
            aria-label={label}
            aria-pressed={open}
            onClick={onToggle}
            className={cn(
              "flex size-7 items-center justify-center rounded-sm hover:bg-list-item-hover",
              open ? "text-foreground" : "text-muted-foreground",
            )}
          />
        }
      >
        <Icon className="size-4" />
      </TooltipTrigger>
      <TooltipContent side="bottom">
        {label} ({shortcut})
      </TooltipContent>
    </Tooltip>
  )
}

/** VS Code title bar: brand left, command center centered, layout controls right. */
export function TitleBar() {
  const { demoMode, version } = useAuth()
  const openPalette = usePaletteStore((s) => s.setOpen)
  const ctx = useToolCtx()
  // Lit when the dock is on screen, not merely flagged open. A dock whose tools
  // are all disabled stays dark, and its button is a no-op.
  const leftVisible = useDockVisible("left")
  const bottomVisible = useDockVisible("bottom")
  const rightVisible = useDockVisible("right")

  const networkId = useFocusedNetworkId()
  const { data: network } = useNetwork(networkId)
  const context = network ? network.name || network.filename : "PyPSA App"

  return (
    <header className="relative flex h-[35px] shrink-0 items-center border-b border-chrome-border bg-chrome px-2 print:hidden">
      <div className="flex items-center gap-2">
        <img src="/favicon.svg" alt="" className="size-5" />
        <span className="text-[13px] font-semibold">PyPSA App</span>
        {version && (
          <Badge>v{version.version}</Badge>
        )}
        {demoMode && <Badge variant="secondary">Demo</Badge>}
      </div>

      <button
        onClick={() => openPalette(true)}
        aria-label="Search commands"
        className="absolute left-1/2 flex h-[22px] w-[38%] max-w-md -translate-x-1/2 items-center gap-2 rounded-sm border border-chrome-border bg-editor px-2 text-[12px] text-muted-foreground hover:bg-list-item-hover"
      >
        <Search className="size-3.5 shrink-0" />
        <span className="truncate">{context}</span>
        <kbd className="ml-auto hidden shrink-0 font-mono text-[10px] md:inline">{KEYS.palette}</kbd>
      </button>

      <div className="ml-auto flex items-center gap-0.5">
        <LayoutControl
          icon={PanelLeft}
          label="Toggle primary side bar"
          shortcut={KEYS.left}
          open={leftVisible}
          onToggle={() => toggleDock("left", ctx)}
        />
        <LayoutControl
          icon={PanelBottom}
          label="Toggle panel"
          shortcut={KEYS.bottom}
          open={bottomVisible}
          onToggle={() => toggleDock("bottom", ctx)}
        />
        <LayoutControl
          icon={PanelRight}
          label="Toggle secondary side bar"
          shortcut={KEYS.right}
          open={rightVisible}
          onToggle={() => toggleDock("right", ctx)}
        />
      </div>
    </header>
  )
}
