import { api, unwrap } from "@/lib/api/client"
import type { ReportResponse } from "@/lib/api/client"
import { queryClient } from "@/lib/api/query-client"
import { showApiError } from "@/lib/api/queries"

/**
 * Create a report in a project and return it. Imperative rather than a mutation
 * hook, since the command palette creates one too and has no component to hang a
 * hook on. The caller decides where the new report opens.
 *
 * A report is only ever reachable through a project, so the project is part of
 * the create rather than a second write that could fail on its own. The
 * project's contents are refetched before this resolves, so the caller's tab
 * meets a contents list that already knows the report.
 *
 * A report over a network gets the server's default template, since there is
 * something to fill it with. A detached one starts empty.
 */
export async function createProjectReport(
  projectId: string,
  networkIds: string[] = [],
  name = "New report",
): Promise<ReportResponse | undefined> {
  try {
    const report = unwrap(
      await api.POST("/api/v1/reports/", {
        body: {
          name,
          project_id: projectId,
          network_ids: networkIds,
          content: networkIds.length ? undefined : { version: 2, sections: [] },
        },
      }),
    )
    queryClient.setQueryData(["report", report.id], report)
    void queryClient.invalidateQueries({ queryKey: ["reports"] })
    await queryClient.invalidateQueries({ queryKey: ["project", projectId, "contents"] })
    return report
  } catch (error) {
    showApiError(error)
    return undefined
  }
}
