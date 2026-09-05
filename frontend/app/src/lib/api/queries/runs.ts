/**
 * Runs: their lifecycle, config snapshot and workflow diff, and the shell's
 * shared view of what is active.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { useNavigate } from "react-router"
import { revealTasks } from "@/stores/shell"
import { api, ApiError, unwrap, type RunCreate, type RunListResponse, type RunResponse } from "../client"
import { runTask } from "../tasks"
import { invalidateProjectLists, invalidateRunLists, keys } from "./keys"
import { showApiError, visibilityMessage } from "./shared"

export interface RunListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  filter_q?: string
}

const NON_TERMINAL = new Set(["QUEUED", "RUNNING"])

export function useRuns(params: RunListParams, enabled = true) {
  return useQuery<RunListResponse>({
    queryKey: keys.runsList(params),
    queryFn: async () => unwrap(await api.GET("/api/v1/runs/", { params: { query: params } })),
    enabled,
    placeholderData: keepPreviousData,
    // Several subscribers share the one list key (the run tool, the active-run
    // count, the list pages); without this each mount refires the request.
    staleTime: 5000,
    refetchInterval: (query) =>
      query.state.data?.data.some((r) => NON_TERMINAL.has(r.status)) ? 5000 : false,
  })
}

export function useRun(id: string | undefined) {
  return useQuery({
    queryKey: keys.run(id),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/runs/{run_id}", { params: { path: { run_id: id! } } })),
    enabled: !!id,
    refetchInterval: (query) => (query.state.data && NON_TERMINAL.has(query.state.data.status) ? 5000 : false),
  })
}

// Rules and outputs change while a run progresses, so viewers of a live run
// poll at the same cadence as the run itself.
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

export function useRunWorkflow(id: string | undefined, live = false) {
  return useQuery({
    queryKey: keys.runWorkflow(id),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/runs/{run_id}/workflow", { params: { path: { run_id: id! } } })),
    enabled: !!id,
    refetchInterval: live ? 5000 : false,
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
    onSuccess: () => {
      toast.success("Run deleted")
      invalidateRunLists(qc)
    },
    onError: showApiError,
  })
}

export function useSetRunVisibility() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, visibility }: { id: string; visibility: "public" | "private" }) =>
      unwrap(await api.PATCH("/api/v1/runs/{run_id}", { params: { path: { run_id: id } }, body: { visibility } })),
    onSuccess: (_data, { id, visibility }) => {
      toast.success(visibilityMessage("Run", visibility))
      qc.invalidateQueries({ queryKey: keys.run(id) })
      invalidateRunLists(qc)
    },
    onError: showApiError,
  })
}

export function useCreateRun() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async ({ body, workflow }: { body: RunCreate; workflow: string | null }) => {
      if (workflow) {
        revealTasks()
        await runTask<unknown>(`Clone ${workflow}`, async () =>
          unwrap(
            await api.POST("/api/v1/projects/{project_id}/workspace", {
              params: { path: { project_id: body.project_id } },
              body: { workflow },
            }),
          ),
        )
        // Invalidates project lists so a dialog still open on this project
        // refetches the now-pinned project before it could retry the clone.
        invalidateProjectLists(qc)
      }
      return unwrap(await api.POST("/api/v1/runs/", { body }))
    },
    onSuccess: (run) => {
      invalidateRunLists(qc)
      navigate(`/runs/${run.id}`)
      toast.success("Run launched")
    },
    onError: showApiError,
  })
}

/**
 * Fetch a run's full record outside the hook lifecycle, for callers (the
 * rerun form) that need it once rather than subscribed. Seeded under the
 * same cache key as useRun, so a rerun and an open detail view share data.
 */
export function fetchRun(qc: QueryClient, runId: string): Promise<RunResponse> {
  return qc.fetchQuery({
    queryKey: keys.run(runId),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/runs/{run_id}", { params: { path: { run_id: runId } } })),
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
 * the rail badge and the completion notices all subscribe to a single query
 * rather than each polling their own.
 */
const SHELL_RUNS: RunListParams = { limit: 50, sort_by: "created_at", sort_dir: "desc" }

export function useActiveRunSummaries(enabled = true) {
  return useRuns(SHELL_RUNS, enabled).data?.data
}

/** Shell activity: in-flight runs, and whether the newest one failed. Shares the viewlet's query. */
export function useActiveRunCount({ enabled = true } = {}) {
  const runs = useActiveRunSummaries(enabled) ?? []
  return {
    active: runs.filter((r) => NON_TERMINAL.has(r.status)).length,
    failed: ["FAILED", "CRASHED"].includes(runs[0]?.status ?? ""),
  }
}
