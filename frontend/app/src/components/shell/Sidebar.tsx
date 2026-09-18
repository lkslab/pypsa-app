/**
 * The app shell's sidebar, built on the shadcn sidebar block. One column that
 * grows from an icon rail to a labeled column. The zustand layout store stays
 * the source of truth for the collapse state. The SidebarProvider in AppShell is
 * wired to it as a controlled component. Brand and search sit on top, then an
 * All runs row, the project switcher and the explorer in the middle, then the
 * footer rows ending in the account profile. Collapsed, labels move into
 * right-side tooltips.
 */
import { useEffect, type ComponentType, type ReactNode } from "react"
import { ChevronsUpDown, LogOut, Play, Search, Settings, Shield } from "lucide-react"
import { NavLink, Link, useLocation } from "react-router"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import { Kbd } from "@/components/ui/kbd"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  Sidebar as SidebarRoot,
} from "@/components/ui/sidebar"
import { useActiveRunCount } from "@/lib/api/queries"
import { isMac, KEYS } from "@/lib/keys"
import { readJson, writeJson } from "@/lib/storage"
import { logout, useAuth } from "@/stores/auth"
import { usePaletteStore } from "@/stores/palette"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { cn } from "@/lib/utils"
import { ProjectSwitcher } from "./ProjectSwitcher"
import { SidebarExplorer } from "./SidebarExplorer"
import { TasksPopover } from "./TasksPopover"

/** One global-nav entry, a link with a right-side tooltip when collapsed. */
function NavItem({
  to,
  icon: Icon,
  label,
  end = false,
  badge,
}: {
  to: string
  icon: ComponentType<{ className?: string }>
  label: string
  end?: boolean
  badge?: ReactNode
}) {
  const { pathname } = useLocation()
  const active = end ? pathname === to : pathname === to || pathname.startsWith(`${to}/`)
  return (
    <SidebarMenuItem>
      <SidebarMenuButton
        tooltip={label}
        isActive={active}
        render={<NavLink to={to} end={end} aria-label={label} />}
      >
        <Icon className="size-4" />
        <span>{label}</span>
      </SidebarMenuButton>
      {badge}
    </SidebarMenuItem>
  )
}

/**
 * Active-run count, an absolutely-positioned pill on the All runs row. A menu badge
 * hides when the rail collapses, which is exactly when the count matters most,
 * so it overlays the icon corner instead and stays visible in both states.
 */
function RunsBadge() {
  const { runsEnabled } = useAuth()
  const runs = useActiveRunCount({ enabled: runsEnabled })
  if (runs.active === 0 && !runs.failed) return null
  const label = `${runs.active} active run(s)${runs.failed ? ", latest run failed" : ""}`
  return (
    <span
      role="status"
      aria-label={label}
      className={cn(
        "pointer-events-none absolute right-1.5 top-1 flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-2xs font-medium tabular-nums",
        runs.failed ? "bg-destructive text-destructive-foreground" : "bg-primary text-primary-foreground",
      )}
    >
      {runs.active}
    </span>
  )
}

/** The last /version payload, so the badge paints before the fetch resolves. */
const VERSION_CACHE_KEY = "pypsa-version-cache"

interface CachedVersion {
  version: string
  pypsa_version: string
}

const isCachedVersion = (v: unknown): v is CachedVersion =>
  !!v &&
  typeof v === "object" &&
  typeof (v as Partial<CachedVersion>).version === "string" &&
  typeof (v as Partial<CachedVersion>).pypsa_version === "string"

const readCachedVersion = (): CachedVersion | null => readJson(VERSION_CACHE_KEY, isCachedVersion)

// Drop the local segment (+g<sha>.d<date>) and the .postN tag, the badge keeps just the release and dev count.
export const shortVersion = (version: string): string => version.split("+")[0].replace(/\.post\d+/, "")

/**
 * Version chip beside the brand. Shows the app version, hovering reveals the
 * pypsa version too. Paints the cached payload first so it never flashes empty.
 */
function VersionBadge() {
  const { version: freshVersion } = useAuth()
  const version = freshVersion ?? readCachedVersion()

  useEffect(() => {
    if (!freshVersion) return
    const { version: v, pypsa_version } = freshVersion
    writeJson(VERSION_CACHE_KEY, { version: v, pypsa_version })
  }, [freshVersion])

  if (!version) return null
  const short = shortVersion(version.version)
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Badge
            variant="default"
            className="ml-auto group-data-[collapsible=icon]:hidden"
          >
            v{short}
          </Badge>
        }
      />
      <TooltipContent side="right">
        <div className="flex flex-col gap-0.5">
          <span>App {version.version}</span>
          <span>PyPSA {version.pypsa_version}</span>
        </div>
      </TooltipContent>
    </Tooltip>
  )
}

function AccountMenu() {
  const { mode, user } = useAuth()
  if (mode !== "authenticated" || !user) return null

  return (
    <SidebarMenuItem>
      <DropdownMenu>
        <DropdownMenuTrigger
          render={
            <SidebarMenuButton
              size="lg"
              aria-label="Account"
              title={user.username}
              className="data-open:bg-sidebar-accent data-open:text-sidebar-accent-foreground"
            />
          }
        >
          <Avatar className="size-8 shrink-0 rounded-lg">
            <AvatarImage src={user.avatar_url ?? undefined} />
            <AvatarFallback className="rounded-lg text-xs">{user.username.slice(0, 2).toUpperCase()}</AvatarFallback>
          </Avatar>
          <div className="grid flex-1 text-left text-sm leading-tight">
            <span className="truncate font-medium">{user.username}</span>
            <span className="truncate text-xs text-muted-foreground">{user.email}</span>
          </div>
          <ChevronsUpDown className="ml-auto size-4" />
        </DropdownMenuTrigger>
        <DropdownMenuContent side="right" align="end" className="min-w-56">
          {/* GroupLabel must sit inside a Group or Base UI throws (error #31). */}
          <DropdownMenuGroup>
            <DropdownMenuLabel className="flex items-center gap-2 font-normal">
              <Avatar className="size-8 shrink-0 rounded-lg">
                <AvatarImage src={user.avatar_url ?? undefined} />
                <AvatarFallback className="rounded-lg text-xs">{user.username.slice(0, 2).toUpperCase()}</AvatarFallback>
              </Avatar>
              <div className="grid flex-1 text-left text-sm leading-tight">
                <span className="truncate font-medium">{user.username}</span>
                <span className="truncate text-xs font-normal text-muted-foreground">{user.email}</span>
              </div>
            </DropdownMenuLabel>
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuItem onClick={logout}>
            <LogOut className="size-4" />
            Log out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </SidebarMenuItem>
  )
}

export function Sidebar() {
  const openPalette = usePaletteStore((s) => s.setOpen)
  const { runsEnabled, canAdminister } = useAuth()
  const expanded = useWorkspaceLayout((s) => s.sidebar)

  // App-wide mod+B toggles the sidebar, mirroring the frame's mac/ctrl guard.
  // The block's built-in shortcut is left off so this stays the only handler and
  // the chat's mod+alt+B never double-fires it.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      useWorkspaceLayout.getState().toggle("sidebar")
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  return (
    <SidebarRoot collapsible="icon" className="border-chrome-border">
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton aria-label="PyPSA App" render={<Link to="/projects" />}>
              <img src="/favicon.svg" alt="" className="size-5 shrink-0" />
              <span className="font-medium whitespace-nowrap">PyPSA App</span>
              <VersionBadge />
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton
              aria-label="Search commands"
              tooltip={{ children: <>Search <Kbd>{KEYS.palette}</Kbd></> }}
              onClick={() => openPalette(true)}
            >
              <Search className="size-4" />
              <span>Search</span>
              <Kbd className="ml-auto">{KEYS.palette}</Kbd>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent>
        <SidebarGroup>
          <SidebarMenu>
            {runsEnabled && <NavItem to="/runs" icon={Play} label="All runs" badge={<RunsBadge />} />}
          </SidebarMenu>
        </SidebarGroup>
        <SidebarGroup className="mt-4">
          <SidebarMenu>
            <ProjectSwitcher expanded={expanded} />
          </SidebarMenu>
        </SidebarGroup>
        <SidebarExplorer expanded={expanded} />
      </SidebarContent>

      <SidebarFooter>
        <SidebarMenu>
          <SidebarMenuItem>
            <TasksPopover expanded={expanded} />
          </SidebarMenuItem>
          <NavItem to="/settings" icon={Settings} label="Settings" />
          {canAdminister && <NavItem to="/admin" icon={Shield} label="Admin" />}
          <AccountMenu />
        </SidebarMenu>
      </SidebarFooter>
      {/* Edge rail, the only in-sidebar collapse affordance now the header holds the trigger. */}
      <SidebarRail aria-label="Sidebar rail" title="Sidebar rail" />
    </SidebarRoot>
  )
}
