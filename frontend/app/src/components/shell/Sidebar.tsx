/**
 * The app's navigation: list pages as plain links, plus a Workspace section
 * that shows the open workspace tabs so that state stays visible from any
 * page. Collapses to an icon rail (mod+B).
 */
import type { ComponentType, ReactNode } from "react"
import {
  Columns2,
  FileText,
  LogOut,
  Moon,
  Network,
  PanelLeft,
  Play,
  Search,
  Settings,
  Shield,
  Sparkles,
  Sun,
  X,
} from "lucide-react"
import { NavLink, Link, useLocation, useNavigate } from "react-router"
import { PypsaIcon } from "@/components/PypsaIcon"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useActiveRunCount, useNetwork, useReport } from "@/lib/api/queries"
import { KEYS } from "@/lib/keys"
import { logout, useAuth } from "@/stores/auth"
import { requestCloseTab } from "@/stores/close-guard"
import { usePaletteStore } from "@/stores/palette"
import { useShellStore } from "@/stores/shell"
import { tabPath, useTabStore, type TabEntry } from "@/stores/tabs"
import { useThemeStore } from "@/stores/theme"
import { cn } from "@/lib/utils"
import { TasksPopover } from "./TasksPopover"

/** One nav row. Collapsed mode keeps the icon and moves the label to a tooltip. */
function NavItem({
  to,
  icon: Icon,
  label,
  collapsed,
  end = false,
  badge,
}: {
  to: string
  icon: ComponentType<{ className?: string }>
  label: string
  collapsed: boolean
  end?: boolean
  badge?: ReactNode
}) {
  const link = (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) =>
        cn(
          "flex h-8 items-center gap-2 rounded-sm px-2 text-[13px]",
          isActive
            ? "bg-accent text-accent-foreground"
            : "text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
          collapsed && "justify-center px-0",
        )
      }
    >
      <span className="relative flex shrink-0">
        <Icon className="size-4" />
        {collapsed && badge}
      </span>
      {!collapsed && (
        <>
          <span className="min-w-0 flex-1 truncate">{label}</span>
          {badge}
        </>
      )}
    </NavLink>
  )
  if (!collapsed) return link
  return (
    <Tooltip>
      <TooltipTrigger render={<span />}>{link}</TooltipTrigger>
      <TooltipContent side="right">{label}</TooltipContent>
    </Tooltip>
  )
}

function RunsBadge() {
  const { runsEnabled } = useAuth()
  const runs = useActiveRunCount({ enabled: runsEnabled })
  if (runs.active === 0 && !runs.failed) return null
  return (
    <span
      className={cn(
        "ml-auto flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] font-medium",
        runs.failed ? "bg-destructive text-white" : "bg-primary text-primary-foreground",
      )}
    >
      {runs.active}
    </span>
  )
}

function TabTitle({ entry }: { entry: TabEntry }) {
  return entry.desc.kind === "network" ? (
    <NetworkTitle networkId={entry.desc.networkId} />
  ) : (
    <ReportTitle reportId={entry.desc.reportId} />
  )
}

function NetworkTitle({ networkId }: { networkId: string }) {
  const { data } = useNetwork(networkId)
  return <>{data ? data.name || data.filename : "…"}</>
}

function ReportTitle({ reportId }: { reportId: string }) {
  const { data } = useReport(reportId)
  return <>{data ? data.name : "…"}</>
}

/** The open workspace tabs, one row each, closable in place. */
function WorkspaceTabs() {
  const groups = useTabStore((s) => s.groups)
  const focusedGroupId = useTabStore((s) => s.focusedGroupId)
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const inWorkspace = pathname.startsWith("/workspace")

  // First occurrence per artifact: the sidebar names what is open, not the split layout.
  const seen = new Set<string>()
  const rows: { groupId: string; entry: TabEntry; active: boolean }[] = []
  for (const g of groups) {
    for (const entry of g.entries) {
      if (seen.has(entry.key)) continue
      seen.add(entry.key)
      rows.push({ groupId: g.id, entry, active: g.id === focusedGroupId && g.activeKey === entry.key })
    }
  }
  if (rows.length === 0) {
    return <p className="px-2 py-1 text-xs text-muted-foreground">No open tabs.</p>
  }

  return (
    <>
      {rows.map(({ groupId, entry, active }) => (
        <div
          key={entry.key}
          className={cn(
            "group flex h-7 items-center gap-2 rounded-sm pl-2 pr-1 text-[13px]",
            active && inWorkspace
              ? "bg-accent text-accent-foreground"
              : "text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
          )}
        >
          <button
            className="flex min-w-0 flex-1 items-center gap-2 text-left"
            onClick={() => {
              useTabStore.getState().activate(groupId, entry.key)
              navigate(tabPath(entry))
            }}
          >
            {entry.desc.kind === "network" ? (
              <PypsaIcon className="size-3.5 shrink-0 opacity-60" />
            ) : (
              <FileText className="size-3.5 shrink-0 opacity-60" />
            )}
            <span className="truncate">
              <TabTitle entry={entry} />
            </span>
          </button>
          <button
            aria-label="Close tab"
            onClick={() => requestCloseTab(groupId, entry.key)}
            className="rounded-sm p-0.5 opacity-0 hover:bg-black/10 group-hover:opacity-60 hover:!opacity-100 dark:hover:bg-white/15"
          >
            <X className="size-3.5" />
          </button>
        </div>
      ))}
    </>
  )
}

function AccountMenu({ collapsed }: { collapsed: boolean }) {
  const { mode, user, version } = useAuth()
  const { setTheme, isDark } = useThemeStore()

  if (mode !== "authenticated" || !user) {
    return (
      <button
        aria-label="Toggle theme"
        onClick={() => setTheme(isDark ? "light" : "dark")}
        className={cn(
          "flex h-8 w-full items-center gap-2 rounded-sm px-2 text-[13px] text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
          collapsed && "justify-center px-0",
        )}
      >
        {isDark ? <Sun className="size-4" /> : <Moon className="size-4" />}
        {!collapsed && <span>{isDark ? "Light theme" : "Dark theme"}</span>}
      </button>
    )
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <button
            aria-label="Account"
            className={cn(
              "flex h-8 w-full items-center gap-2 rounded-sm px-2 text-[13px] text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
              collapsed && "justify-center px-0",
            )}
          />
        }
      >
        <Avatar className="size-5">
          <AvatarImage src={user.avatar_url ?? undefined} />
          <AvatarFallback className="text-[9px]">{user.username.slice(0, 2).toUpperCase()}</AvatarFallback>
        </Avatar>
        {!collapsed && <span className="truncate">{user.username}</span>}
      </DropdownMenuTrigger>
      <DropdownMenuContent side="right" align="end">
        <DropdownMenuLabel>
          <div className="flex flex-col">
            <span>{user.username}</span>
            <span className="text-xs font-normal text-muted-foreground">{user.email}</span>
          </div>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => setTheme(isDark ? "light" : "dark")}>
          {isDark ? <Sun className="size-4" /> : <Moon className="size-4" />}
          Switch to {isDark ? "light" : "dark"} theme
        </DropdownMenuItem>
        <DropdownMenuItem onClick={logout}>
          <LogOut className="size-4" />
          Log out
        </DropdownMenuItem>
        {version && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">
              pypsa {version.pypsa_version} · app {version.version}
            </DropdownMenuLabel>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function Sidebar() {
  const collapsed = useShellStore((s) => s.sidebarCollapsed)
  const toggleSidebar = useShellStore((s) => s.toggleSidebar)
  const openPalette = usePaletteStore((s) => s.setOpen)
  const { runsEnabled, agentEnabled, canAdminister, demoMode, version } = useAuth()

  return (
    <aside
      className={cn(
        "flex shrink-0 flex-col gap-1 border-r border-chrome-border bg-sidebar p-2 print:hidden",
        collapsed ? "w-12 items-stretch" : "w-56",
      )}
    >
      <Link
        to="/networks"
        className={cn("flex h-9 items-center gap-2 px-1.5", collapsed && "justify-center px-0")}
      >
        <img src="/favicon.svg" alt="" className="size-5 shrink-0" />
        {!collapsed && (
          <>
            <span className="text-[13px] font-semibold">PyPSA App</span>
            {version && <Badge>v{version.version}</Badge>}
            {demoMode && <Badge variant="secondary">Demo</Badge>}
          </>
        )}
      </Link>

      <button
        onClick={() => openPalette(true)}
        aria-label="Search commands"
        className={cn(
          "flex h-7 items-center gap-2 rounded-sm border border-chrome-border bg-editor px-2 text-[12px] text-muted-foreground hover:bg-list-item-hover",
          collapsed && "justify-center border-0 bg-transparent px-0",
        )}
      >
        <Search className="size-3.5 shrink-0" />
        {!collapsed && (
          <>
            <span>Search…</span>
            <kbd className="ml-auto font-mono text-[10px]">{KEYS.palette}</kbd>
          </>
        )}
      </button>

      <nav className="mt-2 flex flex-col gap-0.5">
        <NavItem to="/networks" icon={Network} label="Networks" collapsed={collapsed} badge={undefined} />
        {runsEnabled && (
          <NavItem to="/runs" icon={Play} label="Runs" collapsed={collapsed} badge={<RunsBadge />} />
        )}
        <NavItem to="/reports" icon={FileText} label="Reports" collapsed={collapsed} />
        {agentEnabled && (
          <NavItem to="/assistant" icon={Sparkles} label="Assistant" collapsed={collapsed} />
        )}
      </nav>

      <div className="mt-3 flex min-h-0 flex-1 flex-col gap-0.5">
        <NavItem to="/workspace" icon={Columns2} label="Workspace" collapsed={collapsed} end={false} />
        {!collapsed && (
          <div className="min-h-0 overflow-y-auto pl-3">
            <WorkspaceTabs />
          </div>
        )}
      </div>

      <div className="flex flex-col gap-0.5">
        <TasksPopover collapsed={collapsed} />
        <NavItem to="/settings" icon={Settings} label="Settings" collapsed={collapsed} />
        {canAdminister && <NavItem to="/admin" icon={Shield} label="Admin" collapsed={collapsed} />}
        <AccountMenu collapsed={collapsed} />
        <button
          aria-label="Toggle sidebar"
          onClick={toggleSidebar}
          className={cn(
            "flex h-8 items-center gap-2 rounded-sm px-2 text-[13px] text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
            collapsed && "justify-center px-0",
          )}
        >
          <PanelLeft className="size-4" />
          {!collapsed && <span>Collapse ({KEYS.sidebar})</span>}
        </button>
      </div>
    </aside>
  )
}
