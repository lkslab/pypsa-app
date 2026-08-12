import { useEffect, useLayoutEffect, useRef } from "react"
import { useLocation, useNavigate } from "react-router"
import { historyKey, projectLocation, resolveTab, useTabStore } from "@/stores/tabs"

/**
 * The single bridge between the router and the tab store, in two one-directional
 * change-driven flows:
 *
 * URL -> store: a location change (deep link, back/forward, an in-content <Link>)
 * is resolved and absorbed by the store. This is the only url -> store path.
 * "/workspace" is the empty workspace's own projection and is absorbed without
 * touching the store. Mounted only under the /workspace route, so every
 * location it sees is workspace-shaped.
 *
 * Store -> URL: the focused group's active tab is projected back to the address
 * bar. A change of history identity (tab, view — see historyKey) pushes; a
 * refinement of the same place (selection, run sub-tab) replaces. A location the
 * store just absorbed is only canonicalized (replace), never pushed on top of.
 *
 * An unresolvable URL is left alone: the store keeps its groups, the editor area
 * shows "not found", and the bad URL stays visible until the user acts.
 */
export function UrlSync() {
  const navigate = useNavigate()
  const { pathname, search } = useLocation()
  const location = pathname + search
  // Render-time subscriptions only re-run the effect; decisions read fresh state.
  const projected = useTabStore(projectLocation)
  const hk = useTabStore(historyKey)
  /** The one location our own navigate() will echo back; consumed on arrival. */
  const lastNavigated = useRef<string | null>(null)
  /** The location the store last absorbed, so its projection replaces instead of pushing. */
  const absorbed = useRef<string | null>(null)
  /** An unresolvable location. Its deactivate() projection change must not navigate away. */
  const notFoundAt = useRef<string | null>(null)
  const prev = useRef<{ projected: string; hk: string } | null>(null)

  // URL -> store. Layout effect so tabs never paint a stale frame.
  useLayoutEffect(() => {
    if (location === lastNavigated.current) {
      lastNavigated.current = null
      return
    }
    if (pathname === "/workspace") {
      // The bare route is the empty workspace's projection. Absorb without
      // touching the store — the store->URL pass canonicalizes it (replace)
      // to the focused tab if tabs are open.
      absorbed.current = location
      return
    }
    const resolved = resolveTab(pathname, search)
    if (resolved) {
      absorbed.current = location
      useTabStore.getState().syncFromLocation(resolved)
    } else {
      // Unresolvable: deactivate the tabs (a 404 next to a highlighted tab would
      // lie) but keep the URL — the editor area shows "not found" for it.
      notFoundAt.current = location
      useTabStore.getState().deactivate()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location])

  // Store -> URL.
  useEffect(() => {
    const s = useTabStore.getState()
    const now = { projected: projectLocation(s), hk: historyKey(s) }
    const before = prev.current
    prev.current = now
    if (now.projected === location) {
      absorbed.current = null
      return
    }
    if (notFoundAt.current === location) {
      // Swallow the deactivate() for this unresolvable location exactly once,
      // so a later real store change still navigates away.
      notFoundAt.current = null
      return
    }
    if (absorbed.current === location) {
      // The store just absorbed this location — align the URL with its canonical form.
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
  }, [projected, hk, location])

  return null
}
