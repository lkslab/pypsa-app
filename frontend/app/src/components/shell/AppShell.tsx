/**
 * The application frame: nav sidebar on the left, the routed page on the right.
 * Global concerns — run completion notices, dialogs, the sidebar shortcut —
 * live here so pages stay pure content.
 */
import { Suspense, useEffect, useState } from "react"
import { Outlet } from "react-router"
import { ExternalLink, X } from "lucide-react"
import { Spinner } from "@/components/ui/spinner"
import { useRunCompletionNotices } from "@/features/runs/use-run-notices"
import { isMac } from "@/lib/keys"
import { useAuth } from "@/stores/auth"
import { useShellStore } from "@/stores/shell"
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
        className="absolute right-2 rounded-sm p-0.5 hover:bg-white/20"
      >
        <X className="size-4" />
      </button>
    </div>
  )
}

export function AppShell() {
  const { runsEnabled } = useAuth()
  // A run outlives the user's attention, so finishing has to announce itself.
  useRunCompletionNotices(runsEnabled)

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      useShellStore.getState().toggleSidebar()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  return (
    <div className="flex h-full flex-col">
      <DevBanner />
      <div className="flex min-h-0 flex-1">
        <Sidebar />
        <main className="min-w-0 flex-1 bg-editor">
          <Suspense fallback={<Spinner />}>
            <Outlet />
          </Suspense>
        </main>
      </div>
      <AppDialogs />
    </div>
  )
}
