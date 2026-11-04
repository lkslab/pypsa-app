/**
 * Reports: the document itself, its save/conflict handling, and creation.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { queryClient } from "../query-client"
import { api, isNotFound, unwrap, type ReportListItem, type ReportResponse, type ReportUpdate } from "../client"
import { keys } from "./keys"
import { buildFilterQ, showApiError } from "./shared"

/** A save refused because someone else saved first. Carries what the server has now. */
export class ReportConflictError extends Error {
  current?: ReportResponse

  constructor(current?: ReportResponse) {
    super("This report changed since you opened it.")
    this.name = "ReportConflictError"
    this.current = current
  }
}

/** Every report of a project, as a plain read for the `@` picker. */
export async function fetchProjectReports(projectId: string, signal?: AbortSignal): Promise<ReportListItem[]> {
  return unwrap(
    await api.GET("/api/v1/reports/", {
      signal,
      params: { query: { filter_q: buildFilterQ("", { project: [projectId] }) } },
    }),
  )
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
    retry: (count, error) => !isNotFound(error) && count < 1,
  })
}

/**
 * The stored outputs for one report: the last-known outputs per cell and, while
 * a run is in flight, its own progress. Polls every 750ms while `run.state` is
 * `"running"`, so a finished cell shows up well under a second after it lands.
 * Any other state (or no run at all) stops polling.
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
    refetchInterval: (query) => (query.state.data?.run?.state === "running" ? 750 : false),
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
        throw new ReportConflictError((result.error as { report?: ReportResponse } | undefined)?.report)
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
 *  0-based document cell index). The outputs' `run` key is what a run's own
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
 *  carries no optimistic state of its own, just refreshes the outputs. */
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
      // Reset, not remove: a mounted pane refetches and meets the 404.
      qc.resetQueries({ queryKey: keys.report(id) })
      qc.invalidateQueries({ queryKey: keys.reports() })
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

/** Append markdown to the end of a report. No onError, the caller toasts. */
export function useAppendReport() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ reportId, markdown }: { reportId: string; markdown: string }): Promise<ReportResponse> =>
      unwrap(
        await api.POST("/api/v1/reports/{report_id}/append", {
          params: { path: { report_id: reportId } },
          body: { markdown },
        }),
      ),
    onSuccess: (report) => {
      qc.setQueryData(keys.report(report.id), report)
      qc.invalidateQueries({ queryKey: keys.reports() })
    },
  })
}
