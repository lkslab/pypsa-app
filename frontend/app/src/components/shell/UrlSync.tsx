import { useEffect, useLayoutEffect, useRef } from "react"
import { useLocation, useNavigate, useParams } from "react-router"
import { standalonePath, type MemberCheck } from "@/features/workspace/open"
import { historyKey, projectLocation, resolveTab, tabKey, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/** Without a project's contents to check against, every location is let through. */
const ALWAYS: MemberCheck = () => "member"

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
 * bar. A change of history identity (tab, report mode — see historyKey) pushes;
 * a refinement of the same place (selection, run sub-tab) replaces. A location
 * the store just absorbed is only canonicalized (replace), never pushed on top of.
 *
 * An unresolvable URL is left alone: the store keeps its groups, the editor area
 * shows "not found", and the bad URL stays visible until the user acts.
 *
 * `member` is the project's membership test. A location naming an artifact the
 * project does not hold never becomes a tab, it is sent to the artifact's
 * standalone page instead.
 */
export function UrlSync({ member = ALWAYS }: { member?: MemberCheck }) {
  const navigate = useNavigate()
  const { pathname, search } = useLocation()
  const { projectId } = useParams()
  const location = pathname + search
  // The verdict on the location's own artifact. A dep of the url -> store pass,
  // so a late answer is acted on.
  const resolvedHere = resolveTab(pathname, search)
  const verdict = resolvedHere ? member(resolvedHere.desc) : "member"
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

  // The route's project owns the tabs from here on. Cleared on unmount so the
  // actions stay inert outside a project workspace.
  useLayoutEffect(() => {
    useTabStore.getState().setActiveProject(projectId ?? null)
    // Mark this the current project in the sidebar as soon as it is on screen.
    if (projectId) useWorkspaceLayout.getState().visitProject(projectId)
    return () => useTabStore.getState().setActiveProject(null)
  }, [projectId])

  // URL -> store. Layout effect so tabs never paint a stale frame.
  useLayoutEffect(() => {
    if (location === lastNavigated.current) {
      lastNavigated.current = null
      return
    }
    if (pathname.replace(/\/$/, "") === `/projects/${projectId}`) {
      // The bare project route is the empty workspace's projection. Absorb
      // without touching the store. The store->URL pass canonicalizes it
      // (replace) to the focused tab if tabs are open.
      absorbed.current = location
      return
    }
    const resolved = resolveTab(pathname, search)
    if (resolved) {
      // Membership gates the tab. Anything short of a yes leaves the location
      // alone. Unknown while the contents load, and the redirect below for a no.
      if (verdict !== "member") return
      absorbed.current = location
      useTabStore.getState().syncFromLocation(resolved)
    } else {
      // Unresolvable: deactivate the tabs (a 404 next to a highlighted tab would
      // lie) but keep the URL — the editor area shows "not found" for it.
      notFoundAt.current = location
      useTabStore.getState().deactivate()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location, verdict])

  // A location the project does not hold. Sent to the artifact's own page, where
  // it is still viewable. A passive effect, because router navigation on the
  // mounting layout pass is dropped.
  useEffect(() => {
    if (!resolvedHere || verdict === "member" || verdict === "pending") return
    // A confirmed non-member is a verdict on the project's own tab list too. A
    // tab for something the project no longer holds would project this location
    // again on the next visit and bounce the user straight back out, so it goes
    // with the redirect. Contents we could not read say nothing about the tab
    // list, so an unreachable verdict only redirects and the tab survives.
    if (projectId && verdict === "stranger")
      useTabStore.getState().closeTabInProject(projectId, tabKey(resolvedHere.desc))
    lastNavigated.current = standalonePath(resolvedHere.desc)
    navigate(lastNavigated.current, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location, verdict])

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
