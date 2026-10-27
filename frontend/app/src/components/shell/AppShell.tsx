/**
 * The application frame, nav rail on the left and the routed page on the right.
 * Global concerns like run completion notices and dialogs live here so pages
 * stay pure content.
 */
import { Fragment, Suspense, useEffect, useState } from "react"
import { Link, Outlet, useLocation, useMatch } from "react-router"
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
import { useRunCompletionNotices } from "@/features/runs"
import { ChatToggle } from "@/features/workspace"
import { useAuth } from "@/stores/auth"
import { useBreadcrumbSegments } from "@/stores/breadcrumb"
import { useDialogStore } from "@/stores/dialogs"
import { usePaletteStore } from "@/stores/palette"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { AppDialogs } from "./AppDialogs"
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
  const palette = usePaletteStore((s) => s.open)
  useEffect(() => {
    if ((dialog || palette) && isMobile && openMobile) setOpenMobile(false)
  }, [dialog, palette, isMobile, openMobile, setOpenMobile])
  return null
}

/** Header breadcrumbs, a pathname-derived root plus store-published tail. */
export function ShellBreadcrumbs() {
  const { pathname } = useLocation()
  const trailing = useBreadcrumbSegments()
  const first = sectionOf(pathname)
  const rootLabel = SECTIONS[first] ?? "Home"
  const rootHref = first in SECTIONS ? `/${first}` : "/"

  return (
    <Breadcrumb className="min-w-0 flex-1">
      <BreadcrumbList className="min-w-0 flex-nowrap whitespace-nowrap">
        <BreadcrumbItem className="shrink-0">
          <BreadcrumbLink render={<Link to={rootHref} />}>{rootLabel}</BreadcrumbLink>
        </BreadcrumbItem>
        {trailing.map((segment, i) => {
          // The first trailing crumb (the project name on a run route) is the
          // one that gives way first: it alone shrinks, everything else keeps
          // its natural width. Plain min-w-0 keeps the item's default flex
          // (grow 0, shrink 1, basis auto) so it shrinks but never grows, or
          // crumbs would split apart with a gap once there is slack instead
          // of sitting contiguous.
          const shrinks = i === 0
          return (
            <Fragment key={`${segment.label}-${i}`}>
              <BreadcrumbSeparator className="shrink-0" />
              <BreadcrumbItem className={shrinks ? "min-w-0" : "min-w-0 shrink-0"}>
                {segment.href ? (
                  <BreadcrumbLink
                    className="block min-w-0 truncate"
                    render={<Link to={segment.href} />}
                  >
                    {segment.label}
                  </BreadcrumbLink>
                ) : (
                  <BreadcrumbPage className="block min-w-0 truncate">{segment.label}</BreadcrumbPage>
                )}
              </BreadcrumbItem>
            </Fragment>
          )
        })}
      </BreadcrumbList>
    </Breadcrumb>
  )
}

export function AppShell() {
  const { pathname } = useLocation()
  const { runsEnabled } = useAuth()
  // The baseline title for every routed page. A detail page below overrides it.
  useBaselineTitle(SECTIONS[sectionOf(pathname)])
  // A run outlives the user's attention, so finishing has to announce itself.
  useRunCompletionNotices(runsEnabled)
  // The layout store stays the source of truth. The provider mirrors it.
  const expanded = useWorkspaceLayout((s) => s.sidebar)
  // The header row holds the sidebar trigger, the breadcrumbs and, in a
  // project workspace, the chat toggle (here, not in the panel, so it outlives
  // the panel unmounting and can bring it back). A desktop workspace does
  // without the row: the tabs are its header, the sidebar toggles with mod+B
  // or its rail, the chat with mod+alt+B or the palette. Below md it stays,
  // its toggle being the one way to swap the frame between editor and chat.
  const inWorkspace = useMatch("/projects/:projectId/*")
  const isMobile = useIsMobile()
  const header = !inWorkspace || isMobile

  return (
    <>
      <div className="flex h-full min-h-0 flex-col">
        {/* Above the provider so the banner spans the full viewport width. */}
        <DevBanner />
        <SidebarProvider
          open={expanded}
          onOpenChange={(v) => useWorkspaceLayout.setState({ sidebar: v })}
          className="min-h-0 flex-1"
        >
          <Sidebar />
          <CloseMobileSidebarOnDialog />
          <SidebarInset className="min-w-0 bg-editor">
            {header && (
              <div className="flex h-11 shrink-0 items-center gap-2 border-b border-chrome-border px-2">
                <Tooltip>
                  <TooltipTrigger render={<SidebarTrigger />} />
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
            )}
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
