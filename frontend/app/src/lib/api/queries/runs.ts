/**
 * Runs: their lifecycle, config snapshot and workflow diff, and the shell's
 * shared view of what is active.
 */
import { useEffect, useRef } from "react"
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { api, ApiError, unwrap, type RunListResponse, type RunStatus } from "../client"
import { invalidateRunLists, keys } from "./keys"
import { closeDeletedTab } from "@/stores/tabs"
import { projectFilterQ } from "./projects"
import { showApiError } from "./shared"

export interface RunListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  filter_q?: string
}

const NON_TERMINAL = new Set(["QUEUED", "RUNNING"])

export function useRuns(params: RunListParams, enabled = true, { keepPrevious = true } = {}) {
  return useQuery<RunListResponse>({
    queryKey: keys.runsList(params),
    queryFn: async () => unwrap(await api.GET("/api/v1/runs/", { params: { query: params } })),
    enabled,
    placeholderData: keepPrevious ? keepPreviousData : undefined,
    // Several subscribers share the one list key (the run tool, the active-run
    // count, the list pages); without this each mount refires the request.
    staleTime: 5000,
    refetchInterval: (query) =>
      query.state.data?.data.some((r) => NON_TERMINAL.has(r.status)) ? 5000 : false,
  })
}

// ponytail: 500 is the API's ceiling, paginate the explorer category if a project ever exceeds it
const PROJECT_RUNS_LIMIT = 500

/**
 * One project's runs, newest first, on the list's polling cadence. No
 * placeholder, so a project switch never shows the previous project's runs.
 */
export function useProjectRuns(projectId: string | undefined, enabled = true) {
  return useRuns(
    {
      limit: PROJECT_RUNS_LIMIT,
      sort_by: "created_at",
      sort_dir: "desc",
      filter_q: projectId ? projectFilterQ(projectId) : undefined,
    },
    enabled && !!projectId,
    { keepPrevious: false },
  )
}

/**
 * The run the project's open study plans before it is submitted (its Inputs
 * board, lkslab/pypsa-app#496), null when no study is open or its run is out.
 * Polled while mounted, since a study settles its countries and dispatches
 * from the chat.
 */
export function usePlannedRun(projectId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: keys.plannedRun(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/planned-run", {
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: enabled && !!projectId,
    staleTime: 10_000,
    refetchInterval: 30_000,
  })
}

export function useRun(id: string | undefined) {
  return useQuery({
    queryKey: keys.run(id),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/runs/{run_id}", { params: { path: { run_id: id! } } })),
    enabled: !!id,
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 1,
    refetchInterval: (query) => (query.state.data && NON_TERMINAL.has(query.state.data.status) ? 5000 : false),
  })
}

/**
 * A run's status, project and timing, for chips and rows that link to it. The
 * polled active-run list carries a live run for free; a run it lacks (a
 * finished one) is fetched once so the reference still resolves.
 * `fallbackStatus` is a caller's own snapshot (e.g. an armed monitor's), used
 * only until the two queries answer.
 */
export function useResolvedRun(runId: string, fallbackStatus?: RunStatus | null) {
  const fromActive = useActiveRunSummaries()?.find((r) => r.id === runId)
  // Only fetch when the active list does not already carry it, so terminal runs
  // resolve once without joining the polling loop.
  const fallback = useRun(fromActive ? undefined : runId)
  const source = fromActive ?? fallback.data
  return {
    status: (fromActive?.status ?? fallback.data?.status ?? fallbackStatus ?? undefined) as
      | RunStatus
      | undefined,
    projectId: fromActive?.project_id ?? fallback.data?.project_id,
    startedAt: source?.started_at,
    completedAt: source?.completed_at,
    exitCode: source?.exit_code,
    cancelling: source?.cancelling ?? false,
  }
}

// Rules and outputs change while a run progresses, so viewers of a live run
// poll at the same cadence as the run itself.
/**
 * Every job row for a run plus per-rule aggregates, at the same poll cadence as
 * the run itself while it is live. On the render where `live` flips to false the
 * hook refetches once, so the rows a finalize step writes last (the terminal
 * job, the failure detail) land without waiting for a remount.
 */
export function useRunJobs(id: string | undefined, live: boolean) {
  const query = useQuery({
    queryKey: keys.runJobs(id),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/runs/{run_id}/jobs", { params: { path: { run_id: id! } } })),
    enabled: !!id,
    staleTime: 5000,
    refetchInterval: live ? 5000 : false,
  })

  const wasLive = useRef(live)
  useEffect(() => {
    if (wasLive.current && !live) void query.refetch()
    wasLive.current = live
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on live alone, query.refetch is stable enough for this one-shot flip
  }, [live])

  return query
}

/**
 * The config file snapshot captured when a run was created. It never changes, so
 * it is cached forever, and a run predating snapshots answers 404, which is a
 * definitive "none" rather than a transient error and so is not retried.
 */
export function useRunConfig(id: string | undefined) {
  return useQuery({
    queryKey: keys.runConfig(id),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/runs/{run_id}/config", {
          params: { path: { run_id: id! } },
          parseAs: "text",
        }),
      ),
    enabled: !!id,
    staleTime: Infinity,
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 1,
  })
}

/**
 * The semantic diff of a run's frozen config snapshot against the workflow's
 * stock defaults. Like the raw snapshot it never changes, so it is cached forever
 * and a run with no snapshot, pin, or default config answers 404, a definitive
 * "none" that is not retried.
 */
export function useRunConfigDeviations(id: string | undefined) {
  return useQuery({
    queryKey: keys.runConfigDeviations(id),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/runs/{run_id}/config/deviations", {
          params: { path: { run_id: id! } },
        }),
      ),
    enabled: !!id,
    staleTime: Infinity,
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 1,
  })
}

export function useCancelRun() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.POST("/api/v1/runs/{run_id}/cancel", { params: { path: { run_id: id } } })),
    onSuccess: (_data, id) => {
      // The run's status flips in the same view the cancel button lives in.
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: keys.run(id) })
    },
    onError: showApiError,
  })
}

/** Delete a run from either the owner or the admin surface. Mirrors useDeleteNetwork. */
export function useDeleteRun() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, admin }: { id: string; admin?: boolean }) =>
      admin
        ? unwrap(await api.DELETE("/api/v1/admin/runs/{run_id}", { params: { path: { run_id: id } } }))
        : unwrap(await api.DELETE("/api/v1/runs/{run_id}", { params: { path: { run_id: id } } })),
    onSuccess: (_data, { id }) => {
      toast.success("Run deleted")
      closeDeletedTab({ kind: "run", runId: id })
      invalidateRunLists(qc)
      // Another view watching this id must not keep showing the deleted run.
      // react-query keeps stale data on a failed refetch, so an invalidate
      // alone would not do it. Dropping the cached detail and refetching lands
      // the page on its own not-found state instead.
      void qc.resetQueries({ queryKey: keys.run(id) })
    },
    onError: showApiError,
  })
}

/** Hooks with no id take a named flag, so the callsite says what it is gating on. */
export function useUserBackends({ enabled = true } = {}) {
  return useQuery({
    queryKey: keys.backends(),
    queryFn: async () => unwrap(await api.GET("/api/v1/runs/backends")),
    enabled,
    staleTime: 5 * 60_000,
  })
}

export function isTerminalRun(status: string) {
  return !NON_TERMINAL.has(status)
}

/**
 * The recent-runs list the shell watches. One set of params, so the status bar,
 * the Runs badge and the completion notices all subscribe to a single query
 * rather than each polling their own.
 */
const SHELL_RUNS: RunListParams = { limit: 50, sort_by: "created_at", sort_dir: "desc" }

export function useActiveRunSummaries(enabled = true) {
  return useRuns(SHELL_RUNS, enabled).data?.data
}

/**
 * Shell activity: in-flight runs, and whether the newest one failed. Shares
 * the viewlet's query. A `projectId` narrows both to that project's own runs,
 * so the explorer's Runs badge counts only that project's runs, within the
 * shared 50-newest window.
 */
export function useActiveRunCount({ enabled = true, projectId }: { enabled?: boolean; projectId?: string } = {}) {
  const runs = useActiveRunSummaries(enabled) ?? []
  const scoped = projectId ? runs.filter((r) => r.project_id === projectId) : runs
  return {
    active: scoped.filter((r) => NON_TERMINAL.has(r.status)).length,
    failed: ["FAILED", "CRASHED"].includes(scoped[0]?.status ?? ""),
  }
}
