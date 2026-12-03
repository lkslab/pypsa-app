/**
 * The application frame, nav rail on the left and the routed page on the right.
 * Global concerns like run completion notices and dialogs live here so pages
 * stay pure content.
 */
import { Suspense, useEffect, useState } from "react"
import { Link, Outlet, useLocation } from "react-router"
import { ExternalLink, X } from "lucide-react"
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb"
import { Kbd } from "@/components/ui/kbd"
import { SidebarInset, SidebarProvider, SidebarTrigger, useSidebar } from "@/components/ui/sidebar"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { IconButton } from "@/components/icon-button"
import { PageSkeleton } from "@/components/skeletons"
import { useIsMobile } from "@/hooks/use-mobile"
import { useBaselineTitle } from "@/lib/document-title"
import { KEYS } from "@/lib/keys"
import { GITHUB_ISSUES_URL } from "@/lib/links"
import { readString, writeString } from "@/lib/storage"
import { useProject } from "@/lib/api/queries"
import { useRunCompletionNotices } from "@/features/runs"
import { ChatToggle, useProjectId } from "@/workspace"
import { useAuth } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"
import { useShellStore } from "./store"
import { AppDialogs } from "./AppDialogs"
import { CommandPalette } from "./CommandPalette"
import { Sidebar } from "./Sidebar"

const BANNER_KEY = "pypsa-dev-banner-dismissed"

/** Pre-1.0 notice above everything. Dismissal sticks per browser. */
function DevBanner() {
  const [shown, setShown] = useState(() => readString(BANNER_KEY) !== "1")
  if (!shown) return null

  const dismiss = () => {
    writeString(BANNER_KEY, "1")
    setShown(false)
  }

  return (
    <div className="relative flex shrink-0 items-center justify-center bg-primary px-8 py-1.5 text-center text-panel text-primary-foreground print:hidden">
      <span>
        This app is in early development. Report bugs or suggest features by opening an{" "}
        <a
          href={GITHUB_ISSUES_URL}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-0.5 underline underline-offset-2"
        >
          issue
          <ExternalLink className="size-3" />
        </a>
        .
      </span>
      <IconButton
        label="Dismiss"
        onClick={dismiss}
        variant="inverse"
        size="icon-xs"
        className="absolute right-2"
      >
        <X className="size-4" />
      </IconButton>
    </div>
  )
}

/** Root crumb labels by first pathname segment, each linking to its list route. */
const SECTIONS: Record<string, string> = {
  projects: "Projects",
  admin: "Admin",
}

/** The section a pathname belongs to, the key into SECTIONS. */
const sectionOf = (pathname: string): string => pathname.split("/").filter(Boolean)[0] ?? ""

/**
 * Closes the mobile sidebar sheet when a dialog or the palette opens, since
 * the sheet paints above their scrims and would stay bright and interactive.
 */
function CloseMobileSidebarOnDialog() {
  const { isMobile, openMobile, setOpenMobile } = useSidebar()
  const dialog = useDialogStore((s) => s.open)
  const palette = useShellStore((s) => s.paletteOpen)
  useEffect(() => {
    if ((dialog || palette) && isMobile && openMobile) setOpenMobile(false)
  }, [dialog, palette, isMobile, openMobile, setOpenMobile])
  return null
}

/**
 * Header breadcrumbs, a pathname-derived root plus the active project's name.
 * The name crumb alone shrinks and truncates, plain min-w-0 keeps the item's
 * default flex so it never grows and stays contiguous with the root crumb.
 */
export function ShellBreadcrumbs() {
  const { pathname } = useLocation()
  // Decorative observer: a project 404 belongs to the workspace boundary.
  const name = useProject(useProjectId(), { throwOnError: false }).data?.name
  const first = sectionOf(pathname)
  const rootLabel = SECTIONS[first] ?? "Home"
  const rootHref = first in SECTIONS ? `/${first}` : "/"

  return (
    <Breadcrumb className="min-w-0 flex-1">
      <BreadcrumbList className="min-w-0 flex-nowrap whitespace-nowrap">
        <BreadcrumbItem className="shrink-0">
          <BreadcrumbLink render={<Link to={rootHref} />}>{rootLabel}</BreadcrumbLink>
        </BreadcrumbItem>
        {name && (
          <>
            <BreadcrumbSeparator className="shrink-0" />
            <BreadcrumbItem className="min-w-0">
              <BreadcrumbPage className="block min-w-0 truncate">{name}</BreadcrumbPage>
            </BreadcrumbItem>
          </>
        )}
      </BreadcrumbList>
    </Breadcrumb>
  )
}

/** The top row, absent on a desktop workspace where the tab strip is the header. */
function ShellHeader({ inWorkspace }: { inWorkspace: boolean }) {
  const isMobile = useIsMobile()
  if (inWorkspace && !isMobile) return null
  return (
    <div className="flex h-11 shrink-0 items-center gap-2 border-b border-chrome-border px-2">
      <Tooltip>
        <TooltipTrigger render={<SidebarTrigger aria-label="Toggle sidebar" />} />
        <TooltipContent side="bottom">
          Toggle sidebar <Kbd>{KEYS.sidebar}</Kbd>
        </TooltipContent>
      </Tooltip>
      <div className="h-4 w-px bg-border" />
      <ShellBreadcrumbs />
      {inWorkspace && (
        <div className="ml-auto flex items-center">
          <ChatToggle />
        </div>
      )}
    </div>
  )
}

export function AppShell() {
  const { pathname } = useLocation()
  const { runsEnabled } = useAuth()
  // The baseline title for every routed page. A detail page below overrides it.
  useBaselineTitle(SECTIONS[sectionOf(pathname)])
  // A run outlives the user's attention, so finishing has to announce itself.
  useRunCompletionNotices(runsEnabled)
  const desktopExpanded = useShellStore((s) => s.desktopExpanded)
  const setDesktopExpanded = useShellStore((s) => s.setDesktopExpanded)
  // The project on screen is the freshest recent.
  const projectId = useProjectId()
  const inWorkspace = projectId !== undefined
  useEffect(() => {
    if (projectId) useShellStore.getState().visitProject(projectId)
  }, [projectId])

  return (
    <>
      <div className="flex h-full min-h-0 flex-col">
        {/* Above the provider so the banner spans the full viewport width. */}
        <DevBanner />
        <SidebarProvider
          open={desktopExpanded}
          onOpenChange={setDesktopExpanded}
          className="min-h-0 flex-1"
        >
          <Sidebar />
          <CloseMobileSidebarOnDialog />
          <CommandPalette />
          <SidebarInset className="min-w-0 bg-editor">
            <ShellHeader inWorkspace={inWorkspace} />
            <main className="flex min-h-0 flex-1 flex-col">
              <Suspense fallback={<PageSkeleton />}>
                <Outlet />
              </Suspense>
            </main>
          </SidebarInset>
        </SidebarProvider>
      </div>
      <AppDialogs />
    </>
  )
}
