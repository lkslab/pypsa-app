/**
 * The app shell's sidebar, built on the shadcn sidebar block. One column that
 * grows from an icon rail to a labeled column. The SidebarProvider in AppShell
 * owns the open state, persisted desktop-only through the shell store. The header carries the logo, a "/"
 * separator and the project switcher, then Search. The body shows the current
 * project's explorer, nothing off a project route. The footer ends in the
 * account profile. Collapsed, labels move into right-side tooltips.
 */
import { useEffect, type ComponentType } from "react"
import { ChevronsUpDown, LogOut, MessageSquare, Search, Settings, Shield } from "lucide-react"
import { NavLink, Link, useLocation } from "react-router"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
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
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  Sidebar as SidebarRoot,
  useSidebar,
} from "@/components/ui/sidebar"
import { isMac, KEYS } from "@/lib/keys"
import { readJson, writeJson } from "@/lib/storage"
import { useLogout } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { openSettings, showDialog } from "@/stores/dialogs"
import { BalanceCue } from "./BalanceCue"
import { useShellStore } from "./store"
import { ProjectSwitcher } from "./ProjectSwitcher"
import { SidebarExplorer } from "./SidebarExplorer"

/** One global-nav entry, a link with a right-side tooltip when collapsed. Active
 *  matches on the pathname part of `to`, so a query never keeps a link from
 *  highlighting on its own page. */
function NavItem({
  to,
  icon: Icon,
  label,
  end = false,
}: {
  to: string
  icon: ComponentType<{ className?: string }>
  label: string
  end?: boolean
}) {
  const { pathname } = useLocation()
  const base = to.split("?")[0]
  const active = end ? pathname === base : pathname === base || pathname.startsWith(`${base}/`)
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
    </SidebarMenuItem>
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

/**
 * The brand mark: the favicon, linking home. Hovering reveals the app and
 * PyPSA versions on one line, painting the cached payload first so it never
 * flashes empty.
 */
function LogoLink() {
  const { version: freshVersion } = useAuth()
  const version = freshVersion ?? readCachedVersion()

  useEffect(() => {
    if (!freshVersion) return
    const { version: v, pypsa_version } = freshVersion
    writeJson(VERSION_CACHE_KEY, { version: v, pypsa_version })
  }, [freshVersion])

  const trigger = (
    <Button variant="ghost" size="icon" aria-label="PyPSA App" render={<Link to="/projects" />}>
      <img src="/favicon.svg" alt="" className="size-5 shrink-0" />
    </Button>
  )

  if (!version) return trigger

  return (
    <Tooltip>
      <TooltipTrigger render={trigger} />
      <TooltipContent side="right">{`App ${version.version} · PyPSA ${version.pypsa_version}`}</TooltipContent>
    </Tooltip>
  )
}

function AccountMenu() {
  const { mode, user } = useAuth()
  const logout = useLogout()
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
            <AvatarFallback className="rounded-lg text-xs">
              {user.username.slice(0, 2).toUpperCase()}
            </AvatarFallback>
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
                <AvatarFallback className="rounded-lg text-xs">
                  {user.username.slice(0, 2).toUpperCase()}
                </AvatarFallback>
              </Avatar>
              <div className="grid flex-1 text-left text-sm leading-tight">
                <span className="truncate font-medium">{user.username}</span>
                <span className="truncate text-xs font-normal text-muted-foreground">
                  {user.email}
                </span>
              </div>
            </DropdownMenuLabel>
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuItem onClick={() => logout.mutate()}>
            <LogOut className="size-4" />
            Log out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </SidebarMenuItem>
  )
}

export function Sidebar() {
  const openPalette = useShellStore((s) => s.setPaletteOpen)
  const { canAdminister } = useAuth()
  const { open, isMobile, toggleSidebar } = useSidebar()
  // The mobile sheet always shows labels, whatever the desktop flag says.
  const expanded = open || isMobile

  // The block's built-in shortcut is off so this is the only mod+B handler and mod+alt+B never double-fires.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      toggleSidebar()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [toggleSidebar])

  return (
    <SidebarRoot collapsible="icon" className="border-chrome-border">
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <div className="flex items-center gap-1 group-data-[collapsible=icon]:flex-col">
              <LogoLink />
              <ProjectSwitcher expanded={expanded} />
            </div>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton
              aria-label="Search commands"
              tooltip={{
                children: (
                  <>
                    Search <Kbd>{KEYS.palette}</Kbd>
                  </>
                ),
              }}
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
        <SidebarExplorer expanded={expanded} />
      </SidebarContent>

      <SidebarFooter>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton
              tooltip="Send feedback"
              onClick={() => showDialog({ kind: "feedback" })}
            >
              <MessageSquare className="size-4" />
              <span>Send feedback</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton
              aria-label="Settings"
              tooltip="Settings"
              onClick={() => openSettings()}
            >
              <Settings className="size-4" />
              <span>Settings</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
          <BalanceCue />
          {canAdminister && <NavItem to="/admin" icon={Shield} label="Admin" />}
          <AccountMenu />
        </SidebarMenu>
      </SidebarFooter>
      {/* Edge rail, the only in-sidebar collapse affordance. */}
      <SidebarRail aria-label="Sidebar rail" title="Sidebar rail" />
    </SidebarRoot>
  )
}
