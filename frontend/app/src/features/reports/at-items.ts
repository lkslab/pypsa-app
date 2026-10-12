/**
 * Data layer for the report editor's `@` reference picker. Project-scoped
 * run, network and report candidates from their existing list endpoints, in
 * one `Promise.all`. A failed request drops that kind rather than the whole
 * picker, so a flaky list endpoint still leaves the other two usable; an
 * aborted one (the caller refetching on a later keystroke) drops silently,
 * anything else logs a warning naming the kind.
 */
import type { RefKind } from "@/components/references/kinds"
import { api, unwrap, type RunStatus } from "@/lib/api/client"
import { buildFilterQ } from "@/lib/api/queries/shared"
import { formatRelative } from "@/lib/format"
import { encodeRefId } from "@/lib/network-path"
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

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError"
}

/** Runs one kind's fetch for `fetchAtItems`: drops it to `[]` on any failure, the caller's
 *  contract, but only warns (naming `kind`) for a real failure, not the routine abort of a
 *  superseded request. */
async function safely(kind: string, promise: Promise<AtItem[]>): Promise<AtItem[]> {
  return promise.catch((err: unknown) => {
    if (!isAbortError(err)) console.warn(`@ picker: ${kind} items failed`, err)
    return []
  })
}

async function fetchRunItems(projectId: string, query: string, signal?: AbortSignal): Promise<AtItem[]> {
  const { data } = unwrap(
    await api.GET("/api/v1/runs/", {
      signal,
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
    // A list row is a `RunSummary`, not the `RunResponse` `KINDS.run.label` expects (it
    // lacks `networks`), so this stays its own one-liner rather than reusing that spec.
    label: r.configfile ?? runLabel(undefined, r.workflow),
    meta: RUN_STATUS_LABEL[r.status],
    status: r.status,
  }))
}

async function fetchNetworkItems(projectId: string, query: string, signal?: AbortSignal): Promise<AtItem[]> {
  const { data } = unwrap(
    await api.GET("/api/v1/projects/{project_id}/networks", { signal, params: { path: { project_id: projectId } } }),
  )
  // The listing has no server-side search, and only a ready network has a record to cite.
  const needle = query.toLowerCase()
  return data
    .filter((n) => n.state === "ready" && n.name.toLowerCase().includes(needle))
    .slice(0, AT_PAGE)
    .map((n) => ({
      kind: "network",
      id: encodeRefId(n.path),
      label: n.name,
      meta: n.run_id ? "from run" : "uploaded",
    }))
}

async function fetchReportItems(projectId: string, query: string, signal?: AbortSignal): Promise<AtItem[]> {
  const reports = unwrap(
    await api.GET("/api/v1/reports/", {
      signal,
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
      // A list row is a `ReportListItem`, not the `ReportResponse` `KINDS.report.label`
      // expects (it lacks `markdown`), so this stays its own one-liner.
      label: r.name,
      meta: formatRelative(r.updated_at),
    }))
}

/**
 * Grouped run, network, report candidates for the `@` picker, scoped to
 * `projectId` and filtered by `query`. Runs and networks filter server-side
 * on their text fields. Reports have none, so the whole project's reports are
 * fetched once and filtered by name here. `signal` aborts all three in step
 * with the suggestion plugin's own debounced refetch.
 */
export async function fetchAtItems(projectId: string, query: string, signal?: AbortSignal): Promise<AtItem[]> {
  const [runs, networks, reports] = await Promise.all([
    safely("run", fetchRunItems(projectId, query, signal)),
    safely("network", fetchNetworkItems(projectId, query, signal)),
    safely("report", fetchReportItems(projectId, query, signal)),
  ])
  return [...runs, ...networks, ...reports]
}
