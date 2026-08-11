import { api, unwrap } from "@/lib/api/client"
import { queryClient } from "@/lib/api/query-client"
import { showApiError } from "@/lib/api/queries"
import { openTab } from "@/stores/tabs"

/**
 * Create a report and open it. Imperative rather than a mutation hook: the
 * command palette creates one too, and it has no component to hang a hook on.
 *
 * A report over a network gets the server's default template, since there is
 * something to fill it with. A detached one starts empty.
 */
export async function createReport(networkIds: string[] = [], name = "New report") {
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
    openTab({ kind: "report", reportId: report.id })
  } catch (error) {
    showApiError(error)
  }
}
