/**
 * The application frame, nav rail on the left and the routed page on the right.
 * Global concerns like run completion notices and dialogs live here so pages
 * stay pure content.
 */
import { Fragment, Suspense, useState } from "react"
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
import { SidebarInset, SidebarProvider, SidebarTrigger } from "@/components/ui/sidebar"
import { PageSkeleton } from "@/components/skeletons"
import { useRunCompletionNotices } from "@/features/runs/use-run-notices"
import { ChatToggle } from "@/features/workspace/WorkspaceFrame"
import { useAuth } from "@/stores/auth"
import { useBreadcrumbSegments } from "@/stores/breadcrumb"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { AppDialogs } from "./AppDialogs"
import { Sidebar } from "./Sidebar"

const BANNER_KEY = "pypsa-dev-banner-dismissed"

/** Pre-1.0 notice above everything. Dismissal sticks per browser. */
function DevBanner() {
  const [shown, setShown] = useState(() => localStorage.getItem(BANNER_KEY) !== "1")
  if (!shown) return null

  const dismiss = () => {
    localStorage.setItem(BANNER_KEY, "1")
    setShown(false)
  }

  return (
    <div className="relative flex shrink-0 items-center justify-center bg-primary px-8 py-1.5 text-center text-[13px] text-primary-foreground print:hidden">
      <span>
        This app is in early development. Report bugs or suggest features by opening an{" "}
        <a
          href="https://github.com/PyPSA/pypsa-app/issues"
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-0.5 underline underline-offset-2"
        >
          issue
          <ExternalLink className="size-3" />
        </a>
        .
      </span>
      <button
        onClick={dismiss}
        aria-label="Dismiss"
        className="absolute right-2 rounded-sm p-0.5 hover:bg-primary-foreground/20"
      >
        <X className="size-4" />
      </button>
    </div>
  )
}

/** Root crumb labels by first pathname segment, each linking to its list route. */
const SECTIONS: Record<string, string> = {
  networks: "Networks",
  runs: "Runs",
  projects: "Projects",
  reports: "Reports",
  workspace: "Workspace",
  settings: "Settings",
  admin: "Admin",
}

/** Header breadcrumbs, a pathname-derived root plus store-published tail. */
export function ShellBreadcrumbs() {
  const { pathname } = useLocation()
  const trailing = useBreadcrumbSegments()
  const first = pathname.split("/").filter(Boolean)[0] ?? ""
  const rootLabel = SECTIONS[first] ?? "Home"
  const rootHref = first in SECTIONS ? `/${first}` : "/"

  return (
    <Breadcrumb>
      <BreadcrumbList className="flex-nowrap whitespace-nowrap">
        <BreadcrumbItem>
          <BreadcrumbLink render={<Link to={rootHref} />}>{rootLabel}</BreadcrumbLink>
        </BreadcrumbItem>
        {trailing.map((segment, i) => (
          <Fragment key={`${segment.label}-${i}`}>
            <BreadcrumbSeparator />
            <BreadcrumbItem>
              {segment.href ? (
                <BreadcrumbLink render={<Link to={segment.href} />}>
                  {segment.label}
                </BreadcrumbLink>
              ) : (
                <BreadcrumbPage>{segment.label}</BreadcrumbPage>
              )}
            </BreadcrumbItem>
          </Fragment>
        ))}
      </BreadcrumbList>
    </Breadcrumb>
  )
}

export function AppShell() {
  const { runsEnabled } = useAuth()
  // A run outlives the user's attention, so finishing has to announce itself.
  useRunCompletionNotices(runsEnabled)
  // The layout store stays the source of truth. The provider mirrors it.
  const expanded = useWorkspaceLayout((s) => s.sidebar)
  // The chat toggle sits here, not in the panel, so it outlives the panel
  // unmounting and can bring it back. Only a project workspace has a chat.
  const inWorkspace = useMatch("/projects/:projectId/*")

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
          <SidebarInset className="min-w-0 bg-editor">
            <div className="flex h-11 shrink-0 items-center gap-2 border-b border-chrome-border px-2">
              <SidebarTrigger />
              <div className="h-4 w-px bg-border" />
              <ShellBreadcrumbs />
              {inWorkspace && (
                <div className="ml-auto flex items-center">
                  <ChatToggle />
                </div>
              )}
            </div>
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
