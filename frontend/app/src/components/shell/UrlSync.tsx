import { useEffect, useLayoutEffect, useRef } from "react"
import { useLocation, useNavigate, useParams } from "react-router"
import { useArtifactHome, projectPath, type MemberCheck } from "@/lib/open"
import { historyKey, projectLocation, resolvePage, resolveTab, tabKey, useTabStore } from "@/stores/tabs"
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
 * bar. A change of history identity (tab, report mode, see historyKey) pushes.
 * A refinement of the same place (selection, run sub-tab) replaces. A location
 * the store just absorbed is only canonicalized (replace), never pushed on top of.
 *
 * An unresolvable URL is left alone. The store keeps its groups, the editor area
 * shows "not found", and the bad URL stays visible until the user acts. A
 * workspace page route (resolvePage) is handled the same way minus the "not
 * found": the focused group is deactivated so no stale tab reads as current,
 * but the page's own URL stays put rather than falling back to a tab.
 *
 * `member` is the project's membership test, and `home` is what the artifact's
 * own endpoint names as its project regardless of what this project's contents
 * say. The two combine into one verdict, a contents miss that home confirms
 * belongs here still counts as `member`, so a project whose contents cannot be
 * read never costs the user a tab the artifact itself says is theirs. A
 * lingering non-member is a mis-filed URL. Known elsewhere, it is redirected to
 * its own project, unreadable at all, it renders "not found" in place.
 */
export function UrlSync({ member = ALWAYS }: { member?: MemberCheck }) {
  const navigate = useNavigate()
  const { pathname, search } = useLocation()
  const { projectId } = useParams()
  const location = pathname + search
  // The verdict on the location's own artifact. A dep of the url -> store pass,
  // so a late answer is acted on.
  const resolvedHere = resolveTab(pathname, search)
  const contentsVerdict = resolvedHere ? member(resolvedHere.desc) : "member"
  const home = useArtifactHome(resolvedHere?.desc ?? null)
  // Unreadable contents never cost the user a tab the artifact itself claims.
  const verdict =
    contentsVerdict !== "member" && home.projectId === projectId ? "member" : contentsVerdict
  // Render-time subscriptions only re-run the effect, decisions read fresh state.
  const projected = useTabStore(projectLocation)
  const hk = useTabStore(historyKey)
  /** The one location our own navigate() will echo back, consumed on arrival. */
  const lastNavigated = useRef<string | null>(null)
  /** The location the store last absorbed, so its projection replaces instead of pushing. */
  const absorbed = useRef<string | null>(null)
  /**
   * A location whose own deactivate() call (unresolvable, or a workspace page)
   * must not have its resulting projection change navigate away from it.
   */
  const swallowAt = useRef<string | null>(null)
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
    if (resolvePage(pathname, search)) {
      // A workspace page is never a tab. Deactivate so a stale highlighted tab
      // doesn't sit next to it, and swallow the resulting projection change so
      // the page's own URL stays put instead of falling back to a tab.
      swallowAt.current = location
      useTabStore.getState().deactivate()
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
      // Unresolvable, so deactivate the tabs (a 404 next to a highlighted tab
      // would lie) but keep the URL, the editor area shows "not found" for it.
      swallowAt.current = location
      useTabStore.getState().deactivate()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location, verdict])

  // A location this project does not hold. Sent to the artifact's own project,
  // where it is still viewable, or shown as "not found" in place when the
  // artifact cannot be read at all. A passive effect, because router
  // navigation on the mounting layout pass is dropped.
  useEffect(() => {
    if (!resolvedHere || verdict === "member" || verdict === "pending") return
    // A confirmed non-member is a verdict on the project's own tab list too. A
    // tab for something the project no longer holds would project this location
    // again on the next visit and bounce the user straight back out, so it goes
    // with the redirect. Contents we could not read say nothing about the tab
    // list, so an unreachable verdict only redirects and the tab survives.
    if (projectId && verdict === "stranger")
      useTabStore.getState().closeTabInProject(projectId, tabKey(resolvedHere.desc))
    if (home.projectId && home.projectId !== projectId) {
      // The redirect target is a location the store must ABSORB, not an echo
      // of our own navigate(), so it is NOT marked through lastNavigated. The
      // URL -> store pass above runs again on arrival (WorkspaceShell stays
      // mounted across the project change) and syncs the tab normally.
      navigate(projectPath(home.projectId, resolvedHere.desc) + search, { replace: true })
    } else if (home.missing) {
      // Unreadable anywhere, keep the bad URL visible, editor shows "not found".
      swallowAt.current = location
      useTabStore.getState().deactivate()
    }
    // Otherwise home is still loading, wait for it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location, verdict, home.projectId, home.missing])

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
  }, [projected, hk, location])

  return null
}
