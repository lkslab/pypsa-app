/**
 * Runs: their lifecycle, config snapshot and workflow diff, and the shell's
 * shared view of what is active.
 */
import { useEffect, useRef, useState } from "react"
import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query"
import { toast } from "sonner"
import type { paths } from "../schema"
import { api, unwrap } from "../client"
import { isNotFound } from "../errors"
import { openStream } from "../stream"
import type { RunStatus } from "../types"
import { adminKeys } from "./admin"
import { projectFilterQ } from "./projects"
import { gated, showApiError, type ReadOptions } from "./shared"

export type RunListParams = NonNullable<paths["/api/v1/runs/"]["get"]["parameters"]["query"]>

export const runKeys = {
  lists: () => ["runs"] as const,
  list: (params: RunListParams) => ["runs", params] as const,
  detail: (id: string | undefined) => ["run", id] as const,
  jobs: (id: string | undefined) => ["run", id, "jobs"] as const,
  config: (id: string | undefined) => ["run", id, "config"] as const,
  consoleLines: (id: string | undefined) => ["run", id, "console-lines"] as const,
  configDeviations: (id: string | undefined) => ["run", id, "config-deviations"] as const,
}

/** The owner-facing and admin lists show the same runs, so a write to one is a write to both. */
export const invalidateRunLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: runKeys.lists() })
  qc.invalidateQueries({ queryKey: adminKeys.runs() })
}

const NON_TERMINAL = new Set(["QUEUED", "RUNNING"])

export const runsQuery = (params: RunListParams) =>
  queryOptions({
    queryKey: runKeys.list(params),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/api/v1/runs/", { signal, params: { query: params } })),
    // Several subscribers share the one list key (the run tool, the active-run
    // count, the list pages); without this each mount refires the request.
    staleTime: 5000,
  })

export function useRuns(params: RunListParams, opts?: ReadOptions & { keepPrevious?: boolean }) {
  const { keepPrevious = true, ...read } = opts ?? {}
  return useQuery({
    ...runsQuery(params),
    placeholderData: keepPrevious ? keepPreviousData : undefined,
    refetchInterval: (query) =>
      query.state.data?.data.some((r) => NON_TERMINAL.has(r.status)) ? 5000 : false,
    ...read,
  })
}

// ponytail: 500 is the API's ceiling, paginate the explorer category if a project ever exceeds it
const PROJECT_RUNS_LIMIT = 500

/**
 * One project's runs, newest first, on the list's polling cadence. No
 * placeholder, so a project switch never shows the previous project's runs.
 */
export function useProjectRuns(projectId: string | undefined, opts?: ReadOptions) {
  return useRuns(
    {
      limit: PROJECT_RUNS_LIMIT,
      sort_by: "created_at",
      sort_dir: "desc",
      filter_q: projectId ? projectFilterQ(projectId) : undefined,
    },
    {
      ...opts,
      enabled: !!projectId && (opts?.enabled ?? true),
      keepPrevious: false,
    },
  )
}

export const runQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: runKeys.detail(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/runs/{run_id}", {
          signal,
          params: { path: { run_id: id! } },
        }),
      ),
    enabled: !!id,
  })

export function useRun(id: string | undefined, opts?: ReadOptions) {
  const query = runQuery(id)
  return useQuery({
    ...query,
    refetchInterval: (q) => (q.state.data && NON_TERMINAL.has(q.state.data.status) ? 5000 : false),
    ...gated(query, opts),
  })
}

/**
 * A run's status, project and timing, for chips and rows that link to it. The
 * polled active-run list carries a live run for free; a run it lacks (a
 * finished one) is fetched once so the reference still resolves.
 * `fallbackStatus` is a caller's own snapshot (e.g. an armed monitor's), used
 * only until the two queries answer.
 */
export function useResolvedRun(
  runId: string,
  fallbackStatus?: RunStatus | null,
  opts?: ReadOptions,
) {
  const fromActive = useActiveRunSummaries(opts)?.find((r) => r.id === runId)
  // Only fetch when the active list does not already carry it, so terminal runs
  // resolve once without joining the polling loop.
  const fallback = useRun(fromActive ? undefined : runId, opts)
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
export const runJobsQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: runKeys.jobs(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/runs/{run_id}/jobs", {
          signal,
          params: { path: { run_id: id! } },
        }),
      ),
    enabled: !!id,
    staleTime: 5000,
  })

export function useRunJobs(id: string | undefined, live: boolean, opts?: ReadOptions) {
  const options = runJobsQuery(id)
  const query = useQuery({
    ...options,
    refetchInterval: live ? 5000 : false,
    ...gated(options, opts),
  })

  const wasLive = useRef(live)
  useEffect(() => {
    if (wasLive.current && !live) void query.refetch()
    wasLive.current = live
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on live alone, query.refetch is stable enough for this one-shot flip
  }, [live])

  return query
}

/** A finished run's whole console as server-tagged lines, dropped from the cache on close because it can be large. */
export const runConsoleLinesQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: runKeys.consoleLines(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/runs/{run_id}/logs", {
          signal,
          params: { path: { run_id: id! }, query: { format: "json" } },
        }),
      ),
    enabled: !!id,
    staleTime: Infinity,
    gcTime: 0,
  })

export function useRunConsoleLines(id: string | undefined, enabled: boolean) {
  const query = runConsoleLinesQuery(id)
  return useQuery({ ...query, enabled: !!id && enabled })
}

/**
 * The config file snapshot captured when a run was created. It never changes, so
 * it is cached forever, and a run predating snapshots answers 404, which is a
 * definitive "none" rather than a transient error and so is not retried.
 */
export const runConfigQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: runKeys.config(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/runs/{run_id}/config", {
          signal,
          params: { path: { run_id: id! } },
          parseAs: "text",
        }),
      ),
    enabled: !!id,
    staleTime: Infinity,
  })

export function useRunConfig(id: string | undefined, opts?: ReadOptions) {
  const query = runConfigQuery(id)
  return useQuery({ ...query, ...gated(query, opts) })
}

/**
 * The semantic diff of a run's frozen config snapshot against the workflow's
 * stock defaults. Like the raw snapshot it never changes, so it is cached forever
 * and a run with no snapshot, pin, or default config answers 404, a definitive
 * "none" that is not retried.
 */
export const runConfigDeviationsQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: runKeys.configDeviations(id),
    queryFn: async ({ signal }) => {
      try {
        return await unwrap(
          await api.GET("/api/v1/runs/{run_id}/config/deviations", {
            signal,
            params: { path: { run_id: id! } },
          }),
        )
      } catch (error) {
        // No snapshot, pin or default config: "no deviations" is an answer.
        if (isNotFound(error)) return null
        throw error
      }
    },
    enabled: !!id,
    staleTime: Infinity,
  })

export function useRunConfigDeviations(id: string | undefined, opts?: ReadOptions) {
  const query = runConfigDeviationsQuery(id)
  return useQuery({ ...query, ...gated(query, opts) })
}

export function useCancelRun() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.POST("/api/v1/runs/{run_id}/cancel", {
          params: { path: { run_id: id } },
        }),
      ),
    onSuccess: (_data, id) => {
      // The run's status flips in the same view the cancel button lives in.
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: runKeys.detail(id) })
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
        ? unwrap(
            await api.DELETE("/api/v1/admin/runs/{run_id}", {
              params: { path: { run_id: id } },
            }),
          )
        : unwrap(
            await api.DELETE("/api/v1/runs/{run_id}", {
              params: { path: { run_id: id } },
            }),
          ),
    onSuccess: (_data, { id }) => {
      toast.success("Run deleted")
      invalidateRunLists(qc)
      // Another view watching this id must not keep showing the deleted run.
      // react-query keeps stale data on a failed refetch, so an invalidate
      // alone would not do it. Dropping the cached detail and refetching lands
      // the page on its own not-found state instead.
      void qc.resetQueries({ queryKey: runKeys.detail(id) })
    },
    onError: showApiError,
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
const SHELL_RUNS: RunListParams = {
  limit: 50,
  sort_by: "created_at",
  sort_dir: "desc",
}

export function useActiveRunSummaries(opts?: ReadOptions) {
  return useRuns(SHELL_RUNS, opts).data?.data
}

const LOG_MAX_LINES = 5000
const LOG_FLUSH_MS = 250

export type LogStatus = "idle" | "connecting" | "open" | "done"

/**
 * A run's log over SSE, as a bounded ring buffer of lines. The backend's `done`
 * event ends it. A reconnect keeps the buffer, so an upstream that replays from
 * the start duplicates lines until the backend honours Last-Event-ID.
 *
 * `dropped` counts lines the ring buffer discarded, because the start of a log
 * is where the failure usually is and silently losing it reads as a short log
 * rather than a truncated one.
 */
export function useLogStream(url: string | null): {
  lines: string[]
  status: LogStatus
  dropped: number
} {
  const [lines, setLines] = useState<string[]>([])
  const [status, setStatus] = useState<LogStatus>("idle")
  const [dropped, setDropped] = useState(0)

  useEffect(() => {
    setLines([])
    setDropped(0)
    if (!url) {
      setStatus("idle")
      return
    }
    setStatus("connecting")

    const buffer: string[] = []
    let droppedCount = 0
    // Only copy the buffer when something arrived: an idle stream would otherwise
    // hand the log view a new 5000-element array four times a second.
    let dirty = false
    const flush = () => {
      if (!dirty) return
      dirty = false
      setLines([...buffer])
      setDropped(droppedCount)
    }

    let done = false
    const handle = openStream(url, {
      events: ["message", "done"],
      onOpen: () => handle.markSynced(),
      onEvent: (name, data) => {
        if (name === "done") {
          done = true
          flush()
          setStatus("done")
          handle.close()
          return
        }
        buffer.push(...data.split("\n"))
        if (buffer.length > LOG_MAX_LINES) {
          droppedCount += buffer.length - LOG_MAX_LINES
          buffer.splice(0, buffer.length - LOG_MAX_LINES)
        }
        dirty = true
      },
      onStatus: (next) => {
        if (!done && next !== "closed") setStatus(next)
      },
    })
    const timer = setInterval(flush, LOG_FLUSH_MS)

    return () => {
      done = true
      clearInterval(timer)
      handle.close()
    }
  }, [url])

  return { lines, status, dropped }
}
