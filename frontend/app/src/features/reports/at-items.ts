/**
 * Data layer for the report editor's `@` reference picker. Project-scoped run,
 * network and report candidates read through the shared list hooks and
 * filtered client-side on their labels, so typing after `@` issues no request
 * of its own. A kind whose list has no data (loading or failed) contributes
 * nothing, so one flaky list still leaves the other two usable.
 */
import { useCallback } from "react"
import type { RefKind } from "@/components/references/kinds"
import type { RunStatus } from "@/lib/api/types"
import { useProjectNetworks, useProjectReports, useProjectRuns } from "@/lib/api/queries"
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

/** What the editor's `@` extension needs: a getter for the current `useAtItems` function.
 *  A getter rather than a ref object, since tiptap deep-clones plain-object options. */
export interface AtPickerOptions {
  getItems: () => (query: string) => AtItem[]
}

/** Rows per kind on a bare `@` and after filtering. */
export const AT_PAGE = 5

/**
 * Returns a function from the typed `query` to the grouped run, network, report
 * candidates for `projectId`, `AT_PAGE` rows per kind. The three reads opt out of
 * the first-read throw: a failed list drops its kind rather than the editor.
 */
export function useAtItems(projectId: string): (query: string) => AtItem[] {
  const opts = { throwOnError: false }
  const runs = useProjectRuns(projectId, opts).data?.data
  const networks = useProjectNetworks(projectId, opts).data?.data
  const reports = useProjectReports(projectId, opts).data

  return useCallback(
    (query) => {
      const needle = query.toLowerCase()
      const hit = (label: string) => label.toLowerCase().includes(needle)
      const runItems = (runs ?? [])
        .map((r) => ({
          // A list row is a `RunSummary`, not the `RunResponse` `KINDS.run.label` expects (it
          // lacks `networks`), so this stays its own one-liner rather than reusing that spec.
          kind: "run" as const,
          id: r.id,
          label: r.configfile ?? runLabel(undefined, r.workflow),
          meta: RUN_STATUS_LABEL[r.status],
          status: r.status,
        }))
        .filter((r) => hit(r.label))
        .slice(0, AT_PAGE)
      // Only a ready network has a record to cite.
      const networkItems = (networks ?? [])
        .filter((n) => n.state === "ready" && hit(n.name))
        .slice(0, AT_PAGE)
        .map((n) => ({
          kind: "network" as const,
          id: n.path,
          label: n.name,
          meta: n.run_id ? "from run" : "uploaded",
        }))
      const reportItems = (reports ?? [])
        .filter((r) => hit(r.name))
        .slice(0, AT_PAGE)
        .map((r) => ({
          // A list row is a `ReportListItem`, not the `ReportResponse` `KINDS.report.label`
          // expects (it lacks `markdown`), so this stays its own one-liner.
          kind: "report" as const,
          id: r.id,
          label: r.name,
          meta: formatRelative(r.updated_at),
        }))
      return [...runItems, ...networkItems, ...reportItems]
    },
    [runs, networks, reports],
  )
}
