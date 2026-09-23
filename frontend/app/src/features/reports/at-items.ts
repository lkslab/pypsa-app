/**
 * Data layer for the report editor's `@` reference picker: project-scoped
 * run, network and report candidates from their existing list endpoints, in
 * one `Promise.all`. A failed request drops that kind rather than the whole
 * picker, so a flaky list endpoint still leaves the other two usable.
 */
import type { RefKind } from "@/components/references/kinds"
import { api, unwrap, type RunStatus } from "@/lib/api/client"
import { buildFilterQ } from "@/lib/api/queries/shared"
import { formatRelative } from "@/lib/format"
import { runLabel } from "@/lib/run-label"
import { RUN_STATUS_LABEL } from "@/lib/run-status"

export interface AtItem {
  kind: RefKind
  id: string
  label: string
  meta: string
  status?: RunStatus
}

/** Rows per kind on a bare `@` and after filtering. */
export const AT_PAGE = 5

async function fetchRunItems(projectId: string, query: string): Promise<AtItem[]> {
  const { data } = unwrap(
    await api.GET("/api/v1/runs/", {
      params: {
        query: {
          limit: AT_PAGE,
          sort_by: "created_at",
          sort_dir: "desc",
          filter_q: buildFilterQ(query, { project: [projectId] }),
        },
      },
    }),
  )
  return data.map((r) => ({
    kind: "run",
    id: r.id,
    label: r.configfile ?? runLabel(undefined, r.workflow),
    meta: RUN_STATUS_LABEL[r.status],
    status: r.status,
  }))
}

async function fetchNetworkItems(projectId: string, query: string): Promise<AtItem[]> {
  const { data } = unwrap(
    await api.GET("/api/v1/networks/", {
      params: {
        query: {
          limit: AT_PAGE,
          sort_by: "created_at",
          sort_dir: "desc",
          filter_q: buildFilterQ(query, { project: [projectId] }),
        },
      },
    }),
  )
  return data.map((n) => ({
    kind: "network",
    id: n.id,
    label: n.name || n.filename,
    meta: n.source_run_id ? "from run" : "uploaded",
  }))
}

async function fetchReportItems(projectId: string, query: string): Promise<AtItem[]> {
  const reports = unwrap(
    await api.GET("/api/v1/reports/", {
      params: { query: { filter_q: buildFilterQ("", { project: [projectId] }) } },
    }),
  )
  const needle = query.toLowerCase()
  // ponytail: client-side name filter until the reports route grows server-side text fields.
  return reports
    .filter((r) => r.name.toLowerCase().includes(needle))
    .slice(0, AT_PAGE)
    .map((r) => ({
      kind: "report",
      id: r.id,
      label: r.name,
      meta: `updated ${formatRelative(r.updated_at)}`,
    }))
}

/**
 * Grouped run, network, report candidates for the `@` picker, scoped to
 * `projectId` and filtered by `query`. Runs and networks filter server-side
 * on their text fields; reports have none, so the whole project's reports are
 * fetched once and filtered by name here.
 */
export async function fetchAtItems(projectId: string, query: string): Promise<AtItem[]> {
  const [runs, networks, reports] = await Promise.all([
    fetchRunItems(projectId, query).catch(() => []),
    fetchNetworkItems(projectId, query).catch(() => []),
    fetchReportItems(projectId, query).catch(() => []),
  ])
  return [...runs, ...networks, ...reports]
}
