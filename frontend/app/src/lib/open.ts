import { useCallback } from "react"
import { useNavigate } from "react-router"
import { useNetwork, useProjectContents, useReport } from "@/lib/api/queries"
import type { ProjectContentsResponse } from "@/lib/api/client"
import { openTab, type OverviewSection, type TabDescriptor } from "@/stores/tabs"
import { encodeUrlPath } from "@/lib/url-path"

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
  if (desc.kind === "network") return contents.networks.some((n) => n.id === desc.networkId)
  return contents.reports.some((r) => r.id === desc.reportId)
}

export interface ArtifactHome {
  /** The project the artifact's own response names, undefined while unknown. */
  projectId: string | undefined
  /** The artifact could not be read at all (any query error). */
  missing: boolean
}

/**
 * An artifact's own project, straight from the artifact's endpoint rather than
 * a project's contents, the seam UrlSync uses to redirect a mis-filed URL to
 * where the artifact actually lives, even when the route's project cannot say
 * whether it holds it. `changes` and `null` name no artifact, so both yield an
 * unknown, non-missing home.
 */
export function useArtifactHome(desc: TabDescriptor | null): ArtifactHome {
  const network = useNetwork(desc?.kind === "network" ? desc.networkId : undefined)
  const report = useReport(desc?.kind === "report" ? desc.reportId : undefined)
  if (desc?.kind === "network") return { projectId: network.data?.project_id, missing: network.isError }
  if (desc?.kind === "report") return { projectId: report.data?.project_id, missing: report.isError }
  return { projectId: undefined, missing: false }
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
 * else navigates to the artifact's own address, letting UrlSync settle it there
 * (its own project, or "not found" if it has none). An undecided verdict does
 * nothing, so a click never lands somewhere the settled answer would not have
 * sent it.
 */
export function useOpenInProject(projectId: string | undefined) {
  const member = useProjectMembership(projectId)
  const navigate = useNavigate()
  return useCallback(
    (desc: TabDescriptor) => {
      const verdict = member(desc)
      if (verdict === "pending") return
      if (verdict === "member") openTab(desc)
      else if (projectId) navigate(projectPath(projectId, desc))
    },
    [member, navigate, projectId],
  )
}

/** The address an artifact opens at inside a project's workspace. */
export const projectPath = (projectId: string, desc: TabDescriptor): string => {
  const base = `/projects/${projectId}`
  if (desc.kind === "network") return `${base}/networks/${desc.networkId}`
  if (desc.kind === "report") return `${base}/reports/${desc.reportId}`
  if (desc.kind === "file") return `${base}/files/${encodeUrlPath(desc.path)}`
  if (desc.kind === "figures") return `${base}/figures`
  if (desc.kind === "context") return `${base}/context/${encodeURIComponent(desc.sessionId)}`
  if (desc.kind === "knowledge") {
    const path = `${base}/knowledge/${encodeURIComponent(desc.sessionId)}/${encodeUrlPath(desc.path)}`
    return desc.query ? `${path}?${desc.query}` : path
  }
  return `${base}/changes`
}

/** The address a project's overview page opens at, optionally scrolled to a section. */
export const overviewPath = (projectId: string, section?: OverviewSection): string =>
  section ? `/projects/${projectId}/overview?section=${section}` : `/projects/${projectId}/overview`

/** The address a run's own page opens at, a routed workspace page rather than a tab. */
export const runPath = (projectId: string, runId: string, opts?: { section?: string; job?: string }): string => {
  const params = new URLSearchParams()
  if (opts?.section) params.set("section", opts.section)
  if (opts?.job) params.set("job", opts.job)
  const query = params.toString()
  const base = `/projects/${projectId}/runs/${runId}`
  return query ? `${base}?${query}` : base
}
