import { useCallback } from "react"
import { useNavigate } from "react-router"
import { useProjectContents } from "@/lib/api/queries"
import type { ProjectContentsResponse } from "@/lib/api/client"
import { encodePath, openTab, type TabDescriptor } from "@/stores/tabs"

/**
 * Artifact navigation and project-membership logic, built on queries, the
 * router, and the tab store, with no JSX. It lives here rather than in
 * `features/workspace/` because it is consumed by six features plus the
 * shell and the palette, not just the workspace.
 *
 * A project's verdict on an artifact:
 *
 * `member` means the project holds it, `stranger` that fresh contents say it
 * does not. `unreachable` means the contents could not be read, so nothing is
 * proven, and `pending` that a request is still in flight.
 *
 * `stranger` is the only verdict that speaks for the project's tab list. The
 * other two negatives are about our own knowledge, not about the project.
 */
export type Membership = "member" | "stranger" | "unreachable" | "pending"

export type MemberCheck = (desc: TabDescriptor) => Membership

export function memberOf(contents: ProjectContentsResponse | undefined, desc: TabDescriptor): boolean | undefined {
  // The changes, context and figures views are the project's own, not
  // artifacts it may or may not hold; a file tab speaks for a path in the
  // project's own workdir, a knowledge tab for a document one of its sessions read.
  if (
    desc.kind === "changes" ||
    desc.kind === "figures" ||
    desc.kind === "file" ||
    desc.kind === "context" ||
    desc.kind === "knowledge"
  ) {
    return true
  }
  if (!contents) return undefined
  return desc.kind === "network"
    ? contents.networks.some((n) => n.id === desc.networkId)
    : contents.reports.some((r) => r.id === desc.reportId)
}

/**
 * The membership test a project workspace applies before an artifact becomes a
 * tab. A project's tab list only ever holds the project's own objects, and this
 * is the seam that enforces it.
 */
export function useProjectMembership(projectId: string | undefined): MemberCheck {
  const { data, isError, isFetching } = useProjectContents(projectId)
  return useCallback(
    (desc: TabDescriptor) => {
      if (memberOf(data, desc)) return "member"
      // A miss against absent or stale contents waits for the request in flight,
      // so a legitimate member is never turned away mid-refetch.
      if (isFetching) return "pending"
      // Contents we cannot reach prove nothing. The artifact still has a page of
      // its own, which beats leaving the workspace inert until a reload, but a
      // verdict this thin must never cost the user a tab.
      if (isError) return "unreachable"
      if (!data) return "pending"
      return "stranger"
    },
    [data, isError, isFetching],
  )
}

/**
 * Open an artifact inside a project workspace. Members become tabs, everything
 * else goes to its standalone page rather than joining a project it is not in.
 * An undecided verdict does nothing, so a click never lands somewhere the
 * settled answer would not have sent it.
 */
export function useOpenInProject(projectId: string | undefined) {
  const member = useProjectMembership(projectId)
  const navigate = useNavigate()
  return useCallback(
    (desc: TabDescriptor) => {
      const verdict = member(desc)
      if (verdict === "pending") return
      if (verdict === "member") openTab(desc)
      else navigate(standalonePath(desc))
    },
    [member, navigate],
  )
}

/**
 * Where an artifact falls back to outside a project workspace. A network has a
 * page of its own. A report is reachable only through its project, so it falls
 * through to the projects list, which is where that project can be found again.
 */
export const standalonePath = (desc: TabDescriptor): string =>
  desc.kind === "network" ? `/networks/${desc.networkId}` : "/projects"

/** The address an artifact opens at inside a project's workspace. */
export const projectPath = (projectId: string, desc: TabDescriptor): string => {
  const base = `/projects/${projectId}`
  if (desc.kind === "network") return `${base}/networks/${desc.networkId}`
  if (desc.kind === "report") return `${base}/reports/${desc.reportId}`
  if (desc.kind === "file") return `${base}/files/${encodePath(desc.path)}`
  if (desc.kind === "figures") return `${base}/figures`
  return `${base}/changes`
}

/**
 * Open an artifact from a global list. Those lists span every project, so a row
 * click opens the artifact on its own page rather than as a tab in whichever
 * project happens to be active.
 */
export function useOpenStandalone() {
  const navigate = useNavigate()
  return useCallback((desc: TabDescriptor) => navigate(standalonePath(desc)), [navigate])
}
