import { useEffect, useLayoutEffect, useRef } from "react"
import { useLocation, useNavigate, useParams } from "react-router"
import { resolveLocation } from "./codec"
import { historyKey, projectLocation, useTabStore } from "./store"

/**
 * The single bridge between the router and the tab store, in two one-directional
 * change-driven flows:
 *
 * URL -> store: a location change (deep link, back/forward, an in-content <Link>)
 * is resolved and absorbed by the store. This is the only url -> store path.
 * "/projects/:projectId" is the empty workspace's own projection and is absorbed
 * without touching the store. Mounted under a project's workspace route, whose
 * project it makes the active one for as long as it is on screen.
 *
 * Store -> URL: the focused group's active tab is projected back to the address
 * bar. A change of history identity (tab, report mode, see historyKey) pushes.
 * A refinement of the same place (selection, run section) replaces. A location
 * the store just absorbed is only canonicalized (replace), never pushed on top of.
 * A store `redirect` (an open on another project, a tab relocated by the
 * OwnerGuard) is navigated to first. It is not marked as our own echo, so the
 * arrival is absorbed and synced like any location.
 *
 * Whose artifact a tab is, is not decided here: the OwnerGuard closes or
 * relocates it once its pane has asked the server.
 *
 * An unresolvable URL is left alone. The store keeps its groups, the editor area
 * shows "not found", and the bad URL stays visible until the user acts. The
 * focused group is deactivated so no stale tab reads as current.
 */
export function UrlSync() {
  const navigate = useNavigate()
  const { pathname, search } = useLocation()
  const { projectId } = useParams()
  const location = pathname + search
  // Render-time subscriptions only re-run the effect, decisions read fresh state.
  const projected = useTabStore(projectLocation)
  const hk = useTabStore(historyKey)
  const redirect = useTabStore((s) => s.redirect)
  /** The one location our own navigate() will echo back, consumed on arrival. */
  const lastNavigated = useRef<string | null>(null)
  /** The location the store last absorbed, so its projection replaces instead of pushing. */
  const absorbed = useRef<string | null>(null)
  /** An unresolvable location whose deactivate() call must not navigate away. */
  const swallowAt = useRef<string | null>(null)
  const prev = useRef<{ projected: string; hk: string } | null>(null)

  // The route's project owns the tabs from here on. Cleared on unmount so the
  // actions stay inert outside a project workspace.
  useLayoutEffect(() => {
    useTabStore.getState().setActiveProject(projectId ?? null)
    // A redirect left over from before this workspace mounted points nowhere useful.
    useTabStore.getState().clearRedirect()
    return () => useTabStore.getState().setActiveProject(null)
  }, [projectId])

  // URL -> store. Layout effect so tabs never paint a stale frame.
  useLayoutEffect(() => {
    if (location === lastNavigated.current) {
      lastNavigated.current = null
      return
    }
    const resolution = resolveLocation(pathname, search, projectId ?? "")
    if (resolution.status === "root") {
      // The bare project route is the empty workspace's projection. Absorb
      // without touching the store. The store->URL pass canonicalizes it
      // (replace) to the focused tab if tabs are open.
      absorbed.current = location
      return
    }
    if (resolution.status === "tab") {
      absorbed.current = location
      useTabStore.getState().syncFromLocation(resolution.tab)
    } else {
      // Unresolvable, so deactivate the tabs (a 404 next to a highlighted tab
      // would lie) but keep the URL, the editor area shows "not found" for it.
      swallowAt.current = location
      useTabStore.getState().deactivate()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location])

  // Store -> URL.
  useEffect(() => {
    const s = useTabStore.getState()
    if (s.redirect) {
      const { href, replace } = s.redirect
      s.clearRedirect()
      // The old location's projection must not navigate back.
      absorbed.current = null
      prev.current = { projected: projectLocation(s), hk: historyKey(s) }
      navigate(href, { replace })
      return
    }
    const now = { projected: projectLocation(s), hk: historyKey(s) }
    const before = prev.current
    prev.current = now
    if (now.projected === location) {
      absorbed.current = null
      return
    }
    if (swallowAt.current === location) {
      // Swallow the deactivate() for this location exactly once, so a later
      // real store change still navigates away.
      swallowAt.current = null
      return
    }
    if (absorbed.current === location) {
      // The store just absorbed this location, align the URL with its canonical form.
      absorbed.current = null
      lastNavigated.current = now.projected
      navigate(now.projected, { replace: true })
    } else if (before && now.projected !== before.projected) {
      lastNavigated.current = now.projected
      navigate(now.projected, { replace: now.hk === before.hk })
    }
    // Otherwise this is a location the store doesn't speak for (unresolvable URL,
    // or the pre-sync first run): leave it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projected, hk, location, redirect])

  return null
}
