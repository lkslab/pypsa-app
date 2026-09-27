/**
 * Reports: the document itself, its save/conflict handling, and creation.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { clearStash } from "@/stores/report-drafts"
import { clearDirty } from "@/stores/dirty"
import { closeDeletedTab, tabKey } from "@/stores/tabs"
import { queryClient } from "../query-client"
import { api, unwrap, type ReportResponse, type ReportUpdate } from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

/** A save refused because someone else saved first. Carries what the server has now. */
export class ReportConflictError extends Error {
  current?: ReportResponse

  constructor(current?: ReportResponse) {
    super("This report changed since you opened it.")
    this.name = "ReportConflictError"
    this.current = current
  }
}

/**
 * Every report the caller may read, detached ones included. The list endpoint
 * neither pages nor sorts, but it does filter, so the facets go to the server
 * the same way the other lists send theirs.
 */
export function useAllReports(filter_q?: string) {
  return useQuery({
    queryKey: keys.allReports(filter_q),
    queryFn: async () => unwrap(await api.GET("/api/v1/reports/", { params: { query: { filter_q } } })),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })
}

export function useReport(reportId: string | undefined) {
  return useQuery({
    queryKey: keys.report(reportId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/reports/{report_id}", { params: { path: { report_id: reportId! } } }),
      ),
    enabled: !!reportId,
    staleTime: 60_000,
  })
}

/**
 * The run sidecar for one report: the last-known outputs per cell and, while
 * a run is in flight, its own progress. Polls every 5s while `run.state` is
 * `"running"`, so a page left open sees a run to completion without a manual
 * refresh; any other state (or no run at all) stops polling.
 */
export function useReportOutputs(reportId: string | undefined) {
  return useQuery({
    queryKey: keys.reportOutputs(reportId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/reports/{report_id}/outputs", {
          params: { path: { report_id: reportId! } },
        }),
      ),
    enabled: !!reportId,
    refetchInterval: (query) => (query.state.data?.run?.state === "running" ? 5000 : false),
  })
}

/**
 * Save a report, distinguishing the one failure the editor has to handle: a
 * write based on a version someone else replaced comes back 409 with the current
 * report attached, which the draft adopts instead of retrying blind.
 */
/**
 * The one mutation with no onError: the caller has to tell a 409 (adopt the other
 * writer's version) apart from a real failure (stash the edits and say so), and a
 * generic toast here would fire on both.
 */
export function useSaveReport() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: ReportUpdate }) => {
      const result = await api.PUT("/api/v1/reports/{report_id}", {
        params: { path: { report_id: id } },
        body,
      })
      if (result.response.status === 409) {
        const detail = (result.error as { detail?: { report?: ReportResponse } } | undefined)?.detail
        throw new ReportConflictError(detail?.report)
      }
      return unwrap(result)
    },
    onSuccess: (report) => {
      qc.setQueryData(keys.report(report.id), report)
      qc.invalidateQueries({ queryKey: keys.reports() })
    },
  })
}

/** Start a run: every cell (`upto` absent) or a document prefix (`upto`, a
 *  0-based document cell index). The sidecar's `run` key is what a run's own
 *  progress is read from, so a successful start just invalidates the outputs
 *  query rather than caching the `ReportRun` this returns on its own. */
export function useRunReport() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ reportId, upto }: { reportId: string; upto?: number }) =>
      unwrap(
        await api.POST("/api/v1/reports/{report_id}/run", {
          params: { path: { report_id: reportId } },
          body: { upto },
        }),
      ),
    onSuccess: (_data, { reportId }) => {
      qc.invalidateQueries({ queryKey: keys.reportOutputs(reportId) })
    },
    onError: showApiError,
  })
}

/** Stop is idempotent server-side (a no-op 200 when nothing runs), so this
 *  carries no optimistic state of its own, just refreshes the sidecar. */
export function useStopReportRun() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (reportId: string) =>
      unwrap(
        await api.POST("/api/v1/reports/{report_id}/run/stop", {
          params: { path: { report_id: reportId } },
        }),
      ),
    onSuccess: (_data, reportId) => {
      qc.invalidateQueries({ queryKey: keys.reportOutputs(reportId) })
    },
    onError: showApiError,
  })
}

export function useClearReportOutputs() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (reportId: string) =>
      unwrap(
        await api.DELETE("/api/v1/reports/{report_id}/outputs", {
          params: { path: { report_id: reportId } },
        }),
      ),
    onSuccess: (_data, reportId) => {
      qc.invalidateQueries({ queryKey: keys.reportOutputs(reportId) })
    },
    onError: showApiError,
  })
}

export function useDeleteReport() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.DELETE("/api/v1/reports/{report_id}", { params: { path: { report_id: id } } })),
    onSuccess: (_data, id) => {
      toast.success("Report deleted")
      qc.removeQueries({ queryKey: keys.report(id) })
      qc.invalidateQueries({ queryKey: keys.reports() })
      // A deleted report has nowhere to save to, so held edits must not leave a
      // close guard behind on a tab that is about to disappear anyway.
      clearStash(id)
      clearDirty(tabKey({ kind: "report", reportId: id }))
      closeDeletedTab({ kind: "report", reportId: id })
    },
    onError: showApiError,
  })
}

/**
 * Create a report in a project and return it. Imperative rather than a mutation
 * hook, since the command palette creates one too and has no component to hang a
 * hook on. The caller decides where the new report opens.
 *
 * A report is only ever reachable through a project, so the project is part of
 * the create rather than a second write that could fail on its own. The
 * project's contents are refetched before this resolves, so the caller's tab
 * meets a contents list that already knows the report.
 */
export async function createProjectReport(
  projectId: string,
  name = "New report",
): Promise<ReportResponse | undefined> {
  try {
    const report = unwrap(
      await api.POST("/api/v1/reports/", {
        body: { name, project_id: projectId, markdown: "" },
      }),
    )
    queryClient.setQueryData(keys.report(report.id), report)
    void queryClient.invalidateQueries({ queryKey: keys.reports() })
    await queryClient.invalidateQueries({ queryKey: keys.projectContents(projectId) })
    toast.success("Report created")
    return report
  } catch (error) {
    showApiError(error)
    return undefined
  }
}
