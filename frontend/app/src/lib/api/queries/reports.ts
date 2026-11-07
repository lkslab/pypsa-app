/**
 * Reports: the document itself, its save/conflict handling, and creation.
 */
import {
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query"
import { toast } from "sonner"
import { api, unwrap } from "../client"
import type { ReportResponse, ReportUpdate } from "../types"
import { projectKeys } from "./projects"
import { buildFilterQ, gated, showApiError, type ReadOptions } from "./shared"

/** A save refused because someone else saved first. Carries what the server has now. */
export class ReportConflictError extends Error {
  current?: ReportResponse

  constructor(current?: ReportResponse) {
    super("This report changed since you opened it.")
    this.name = "ReportConflictError"
    this.current = current
  }
}

export const reportKeys = {
  lists: () => ["reports"] as const,
  list: (projectId: string | undefined) => ["reports", projectId] as const,
  /** Every open report's own query, across every id: a session not yet bound
   * to a report cannot say which one its save_report or edit_report wrote. */
  root: () => ["report"] as const,
  detail: (reportId: string | undefined) => ["report", reportId] as const,
  outputs: (reportId: string | undefined) => ["report", reportId, "outputs"] as const,
}

export const projectReportsQuery = (projectId: string | undefined) =>
  queryOptions({
    queryKey: reportKeys.list(projectId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/reports/", {
          signal,
          params: { query: { filter_q: buildFilterQ("", { project: [projectId!] }) } },
        }),
      ),
    enabled: !!projectId,
  })

/** Every report of a project. */
export function useProjectReports(projectId: string | undefined, opts?: ReadOptions) {
  const query = projectReportsQuery(projectId)
  return useQuery({ ...query, ...gated(query, opts) })
}

export const reportQuery = (reportId: string | undefined) =>
  queryOptions({
    queryKey: reportKeys.detail(reportId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/reports/{report_id}", {
          signal,
          params: { path: { report_id: reportId! } },
        }),
      ),
    enabled: !!reportId,
    staleTime: 60_000,
  })

export function useReport(reportId: string | undefined, opts?: ReadOptions) {
  const query = reportQuery(reportId)
  return useQuery({ ...query, ...gated(query, opts) })
}

/**
 * The stored outputs for one report: the last-known outputs per cell and, while
 * a run is in flight, its own progress. Polls every 750ms while `run.state` is
 * `"running"`, so a finished cell shows up well under a second after it lands.
 * Any other state (or no run at all) stops polling.
 */
export const reportOutputsQuery = (reportId: string | undefined) =>
  queryOptions({
    queryKey: reportKeys.outputs(reportId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/reports/{report_id}/outputs", {
          signal,
          params: { path: { report_id: reportId! } },
        }),
      ),
    enabled: !!reportId,
  })

export function useReportOutputs(reportId: string | undefined, opts?: ReadOptions) {
  const query = reportOutputsQuery(reportId)
  return useQuery({
    ...query,
    refetchInterval: (q) => (q.state.data?.run?.state === "running" ? 750 : false),
    ...gated(query, opts),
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
        throw new ReportConflictError(
          (result.error as { report?: ReportResponse } | undefined)?.report,
        )
      }
      return unwrap(result)
    },
    onSuccess: (report) => {
      qc.setQueryData(reportKeys.detail(report.id), report)
      qc.invalidateQueries({ queryKey: reportKeys.lists() })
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
      qc.invalidateQueries({ queryKey: reportKeys.outputs(reportId) })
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
      qc.invalidateQueries({ queryKey: reportKeys.outputs(reportId) })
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
      qc.invalidateQueries({ queryKey: reportKeys.outputs(reportId) })
    },
    onError: showApiError,
  })
}

export function useDeleteReport() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/v1/reports/{report_id}", { params: { path: { report_id: id } } }),
      ),
    onSuccess: (_data, id) => {
      toast.success("Report deleted")
      // Reset, not remove: a mounted pane refetches and meets the 404.
      qc.resetQueries({ queryKey: reportKeys.detail(id) })
      qc.invalidateQueries({ queryKey: reportKeys.lists() })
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
  qc: QueryClient,
  projectId: string,
  name = "New report",
): Promise<ReportResponse | undefined> {
  try {
    const report = unwrap(
      await api.POST("/api/v1/reports/", {
        body: { name, project_id: projectId, markdown: "" },
      }),
    )
    qc.setQueryData(reportKeys.detail(report.id), report)
    void qc.invalidateQueries({ queryKey: reportKeys.lists() })
    await qc.invalidateQueries({ queryKey: projectKeys.contents(projectId) })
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
    mutationFn: async ({
      reportId,
      markdown,
    }: {
      reportId: string
      markdown: string
    }): Promise<ReportResponse> =>
      unwrap(
        await api.POST("/api/v1/reports/{report_id}/append", {
          params: { path: { report_id: reportId } },
          body: { markdown },
        }),
      ),
    onSuccess: (report) => {
      qc.setQueryData(reportKeys.detail(report.id), report)
      qc.invalidateQueries({ queryKey: reportKeys.lists() })
    },
  })
}
