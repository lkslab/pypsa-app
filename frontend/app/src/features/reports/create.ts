import { api, unwrap } from "@/lib/api/client"
import type { ReportResponse } from "@/lib/api/client"
import { queryClient } from "@/lib/api/query-client"
import { showApiError } from "@/lib/api/queries"

/**
 * Create a report and return it. Imperative rather than a mutation hook: the
 * command palette creates one too, and it has no component to hang a hook on.
 * The caller decides where the new report opens (page or workspace tab).
 *
 * A report over a network gets the server's default template, since there is
 * something to fill it with. A detached one starts empty.
 */
export async function createReport(
  networkIds: string[] = [],
  name = "New report",
): Promise<ReportResponse | undefined> {
  try {
    const report = unwrap(
      await api.POST("/api/v1/reports/", {
        body: {
          name,
          network_ids: networkIds,
          content: networkIds.length ? undefined : { version: 2, sections: [] },
        },
      }),
    )
    queryClient.setQueryData(["report", report.id], report)
    void queryClient.invalidateQueries({ queryKey: ["reports"] })
    return report
  } catch (error) {
    showApiError(error)
    return undefined
  }
}
