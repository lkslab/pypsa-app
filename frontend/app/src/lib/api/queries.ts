/**
 * The cached reads and writes of the domain — networks, components, reports,
 * runs, users. A component calls a hook and reads isPending; it never picks an
 * invalidation key or catches an ApiError itself. Mutations declare their own
 * invalidations, their success toast and `onError: showApiError`.
 *
 * Three kinds of call deliberately stay outside, because react-query's cache is
 * not what they need:
 *   - session bootstrap (stores/auth.tsx) branches on 401/400 to decide the app's
 *     mode before any of this exists;
 *   - composite readers (features/map/geodata.ts, features/reports/data.ts)
 *     fan out several requests and reshape them, then hand the result to a hook
 *     here or to their own useQuery;
 *   - lib/api/tasks.ts is the polling transport the task-backed mutations above
 *     are built on.
 * Anything else that talks to the backend belongs in this file.
 *
 * This module and ./tasks.ts import from stores/ — the only place under lib/
 * that does, and deliberately: a write's consequences reach past the cache, so
 * deleting a network closes the tab pointing at it and a background task
 * reports its progress. The rest of lib/ is a leaf.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { clearStash } from "@/features/reports/draft-stash"
import { clearDirty } from "@/stores/dirty"
import { useNavigate } from "react-router"
import { closeDeletedTab, tabKey } from "@/stores/tabs"
import { runTask } from "./tasks"
import {
  api,
  ApiError,
  unwrap,
  type NetworkListResponse,
  type ReportResponse,
  type ReportUpdate,
  type RunCreate,
  type RunListResponse,
  type UserRole,
} from "./client"

// ---------- Filter AST ----------

export type FilterAst =
  | { type: "text"; value: string }
  | { type: "in"; field: string; values: string[] }
  | { type: "and"; children: FilterAst[] }
  | { type: "or"; children: FilterAst[] }
  | { type: "not"; child: FilterAst }

export function buildFilterQ(search: string, facets: Record<string, string[]>): string | undefined {
  const children: FilterAst[] = []
  if (search.trim()) children.push({ type: "text", value: search.trim() })
  for (const [field, values] of Object.entries(facets)) {
    if (values.length) children.push({ type: "in", field, values })
  }
  if (!children.length) return undefined
  return JSON.stringify(children.length === 1 ? children[0] : { type: "and", children })
}

// ---------- Version / auth ----------

export function useVersion() {
  return useQuery({
    queryKey: ["version"],
    queryFn: async () => unwrap(await api.GET("/api/v1/version/")),
    staleTime: Infinity,
  })
}

/**
 * The owner-facing and admin lists show the same networks and runs, so a write to
 * one is a write to both. Every mutation goes through these rather than picking
 * keys per call site, where the admin one kept being the one left out.
 */
const invalidateNetworkLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: ["networks"] })
  qc.invalidateQueries({ queryKey: ["admin", "networks"] })
}

const invalidateRunLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: ["runs"] })
  qc.invalidateQueries({ queryKey: ["admin", "runs"] })
}

// ---------- Networks ----------

export interface NetworkListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  filter_q?: string
}

/** Params for consumers that just need names (tab strip, palette) — one shared cache entry. */
export const NETWORK_NAME_LOOKUP: NetworkListParams = {
  limit: 100,
  sort_by: "created_at",
  sort_dir: "desc",
}

export function useNetworks(params: NetworkListParams) {
  return useQuery<NetworkListResponse>({
    queryKey: ["networks", params],
    queryFn: async () => unwrap(await api.GET("/api/v1/networks/", { params: { query: params } })),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })
}

export function useNetwork(id: string | undefined) {
  return useQuery({
    queryKey: ["network", id],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/networks/{network_id}", { params: { path: { network_id: id! } } })),
    enabled: !!id,
    staleTime: 60_000,
  })
}

export function useUpdateNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({
      id,
      ...body
    }: {
      id: string
      name?: string | null
      visibility?: "public" | "private" | null
    }) =>
      unwrap(
        await api.PATCH("/api/v1/networks/{network_id}", {
          params: { path: { network_id: id } },
          body,
        }),
      ),
    onSuccess: (_data, { id, name, visibility }) => {
      // Visibility is security-relevant and the only on-screen trace is a 14px
      // icon in a row, so say what changed.
      if (visibility) toast.success(visibilityMessage("Network", visibility))
      else if (name !== undefined) toast.success("Network renamed")
      qc.invalidateQueries({ queryKey: ["network", id] })
      invalidateNetworkLists(qc)
    },
    onError: showApiError,
  })
}

/** One sentence for "who can see this now", shared by networks and runs. */
const visibilityMessage = (subject: string, visibility: "public" | "private") =>
  visibility === "public"
    ? `${subject} is now public — everyone signed in to this server can open it`
    : `${subject} is now private`

/**
 * Delete a network from either the owner or the admin surface. Both lists show
 * the same network and its tab now points at nothing, so the invalidations and
 * the tab close live here rather than at each call site.
 */
export function useDeleteNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, admin }: { id: string; admin?: boolean }) =>
      admin
        ? unwrap(
            await api.DELETE("/api/v1/admin/networks/{network_id}", {
              params: { path: { network_id: id } },
            }),
          )
        : unwrap(
            await api.DELETE("/api/v1/networks/{network_id}", { params: { path: { network_id: id } } }),
          ),
    onSuccess: (_data, { id }) => {
      toast.success("Network deleted")
      invalidateNetworkLists(qc)
      closeDeletedTab({ kind: "network", networkId: id })
    },
    onError: showApiError,
  })
}

/** What an import task reports back. The id is what lets us open the network. */
type ImportResult = { data?: { network_id?: string } } | null

/**
 * A file and a URL are two sources for one operation: both run as background
 * tasks and both end in the same invalidation. An import can take half an hour,
 * so the caller fires and forgets — these callbacks live on the hook rather than
 * the mutate call, which is what lets them outlive the dialog that started them.
 */
export function useImportNetwork() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (source: { file: File } | { url: string }) => {
      if ("file" in source) {
        const form = new FormData()
        form.append("file", source.file)
        return runTask<ImportResult>(`Upload ${source.file.name}`, async () =>
          unwrap(
            // The generated type describes the multipart field, not the FormData
            // carrying it; openapi-fetch passes a FormData body through untouched.
            await api.POST("/api/v1/networks/", { body: form as unknown as { file: string } }),
          ),
        )
      }
      return runTask<ImportResult>("Import from URL", async () =>
        unwrap(await api.POST("/api/v1/networks/from-url", { body: { url: source.url } })),
      )
    },
    onSuccess: (result) => {
      invalidateNetworkLists(qc)
      const id = result?.data?.network_id
      // Offered, not forced: the import finishes long after the user moved on,
      // so stealing focus with a navigation would interrupt whatever they do now.
      toast.success(
        "Network imported",
        id
          ? { action: { label: "Open network", onClick: () => navigate(`/workspace/networks/${id}`) } }
          : undefined,
      )
    },
    onError: showApiError,
  })
}

// ---------- Components ----------

export interface ComponentParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  search?: string
  /** Exact index match, for looking up one known element. */
  name_eq?: string
}

export function useComponentData(networkId: string | undefined, component: string | undefined, params: ComponentParams) {
  return useQuery({
    queryKey: ["components", networkId, component, params],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/components/{component_name}", {
          params: {
            path: { network_id: networkId!, component_name: component! },
            query: params,
          },
        }),
      ),
    enabled: !!networkId && !!component,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })
}

// ---------- Reports ----------

/** A save refused because someone else saved first. Carries what the server has now. */
export class ReportConflictError extends Error {
  current?: ReportResponse

  constructor(current?: ReportResponse) {
    super("This report changed since you opened it.")
    this.name = "ReportConflictError"
    this.current = current
  }
}

export function useNetworkReports(networkId: string | undefined) {
  return useQuery({
    queryKey: ["reports", networkId],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/reports/", { params: { query: { network_id: networkId! } } })),
    enabled: !!networkId,
    staleTime: 60_000,
  })
}

/** Every report the caller may read, detached ones included. */
export function useAllReports() {
  return useQuery({
    queryKey: ["reports", "all"],
    queryFn: async () => unwrap(await api.GET("/api/v1/reports/", {})),
    staleTime: 60_000,
  })
}

export function useReport(reportId: string | undefined) {
  return useQuery({
    queryKey: ["report", reportId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/reports/{report_id}", { params: { path: { report_id: reportId! } } }),
      ),
    enabled: !!reportId,
    staleTime: 60_000,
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
      qc.setQueryData(["report", report.id], report)
      qc.invalidateQueries({ queryKey: ["reports"] })
    },
  })
}

export function useDeleteReport() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.DELETE("/api/v1/reports/{report_id}", { params: { path: { report_id: id } } })),
    onSuccess: (_data, id) => {
      toast.success("Report deleted")
      qc.removeQueries({ queryKey: ["report", id] })
      qc.invalidateQueries({ queryKey: ["reports"] })
      // A deleted report has nowhere to save to, so held edits must not leave a
      // close guard behind on a tab that is about to disappear anyway.
      clearStash(id)
      clearDirty(tabKey({ kind: "report", reportId: id }))
      closeDeletedTab({ kind: "report", reportId: id })
    },
    onError: showApiError,
  })
}

// ---------- Runs ----------

export interface RunListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  filter_q?: string
}

const NON_TERMINAL = new Set(["PENDING", "SETUP", "RUNNING", "UPLOADING"])

export function useRuns(params: RunListParams, enabled = true) {
  return useQuery<RunListResponse>({
    queryKey: ["runs", params],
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
    queryKey: ["run", id],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/runs/{run_id}", { params: { path: { run_id: id! } } })),
    enabled: !!id,
    refetchInterval: (query) => (query.state.data && NON_TERMINAL.has(query.state.data.status) ? 5000 : false),
  })
}

// Rules and outputs change while a run progresses, so viewers of a live run
// poll at the same cadence as the run itself.
export function useRunWorkflow(id: string | undefined, live = false) {
  return useQuery({
    queryKey: ["run-workflow", id],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/runs/{run_id}/workflow", { params: { path: { run_id: id! } } })),
    enabled: !!id,
    refetchInterval: live ? 5000 : false,
  })
}

export function useRunOutputs(id: string | undefined, live = false) {
  return useQuery({
    queryKey: ["run-outputs", id],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/runs/{run_id}/outputs", { params: { path: { run_id: id! } } })),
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
      toast.success("Cancellation requested")
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: ["run", id] })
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
      qc.invalidateQueries({ queryKey: ["run", id] })
      invalidateRunLists(qc)
    },
    onError: showApiError,
  })
}

export function useCreateRun() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (body: RunCreate) => unwrap(await api.POST("/api/v1/runs/", { body })),
    onSuccess: (run) => {
      invalidateRunLists(qc)
      navigate(`/runs/${run.id}`)
    },
    onError: showApiError,
  })
}

/** Hooks with no id take a named flag, so the callsite says what it is gating on. */
export function useUserBackends({ enabled = true } = {}) {
  return useQuery({
    queryKey: ["backends"],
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
    failed: ["FAILED", "ERROR"].includes(runs[0]?.status ?? ""),
  }
}

// ---------- Admin ----------

/**
 * The admin lists take the same params as the owner-facing ones and return the
 * same shapes, so the admin surface reuses useListState and ListTable rather
 * than re-implementing search, sort and paging.
 */
export function useAdminNetworks(params: NetworkListParams) {
  return useQuery<NetworkListResponse>({
    queryKey: ["admin", "networks", params],
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/networks", { params: { query: params } })),
    placeholderData: keepPreviousData,
  })
}

export function useAdminRuns(params: RunListParams) {
  return useQuery<RunListResponse>({
    queryKey: ["admin", "runs", params],
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/runs", { params: { query: params } })),
    placeholderData: keepPreviousData,
  })
}

export function useAdminUsers() {
  return useQuery({
    queryKey: ["admin", "users"],
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/users", { params: { query: { limit: 200 } } })),
  })
}

export function useAdminBackends() {
  return useQuery({
    queryKey: ["admin", "backends"],
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/backends")),
  })
}

/**
 * What a user owns. Deleting the user cascades to all of it (every owner FK is
 * ON DELETE CASCADE), so the delete confirm reads these counts to say what is
 * actually about to be destroyed.
 */
export function useAdminUserStats(userId: string | undefined) {
  return useQuery({
    queryKey: ["admin", "user-stats", userId],
    enabled: !!userId,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/admin/users/{user_id}/stats", {
          params: { path: { user_id: userId! } },
        }),
      ),
  })
}

// ---------- Admin users ----------

/**
 * Assignable roles, in the order the admin UI offers them. `satisfies` ties the
 * members to the generated union, and the sentinel below fails to compile if the
 * schema grows a role this list forgets.
 */
export const USER_ROLES = ["admin", "user", "bot", "pending"] as const satisfies readonly UserRole[]
type _EveryRoleListed = Exclude<UserRole, (typeof USER_ROLES)[number]> extends never ? true : never
const _everyRoleListed: _EveryRoleListed = true
void _everyRoleListed

const invalidateUsers = (qc: ReturnType<typeof useQueryClient>) =>
  qc.invalidateQueries({ queryKey: ["admin", "users"] })

export function useSetUserRole() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ userId, role }: { userId: string; role: UserRole }) =>
      unwrap(
        await api.PATCH("/api/v1/admin/users/{user_id}/role", {
          params: { path: { user_id: userId } },
          body: { role },
        }),
      ),
    onSuccess: (_data, { role }) => {
      // Its siblings toast; without one the select just closes and the admin
      // cannot tell whether a privilege change took.
      toast.success(role === "pending" ? "Access revoked, user set to pending" : `Role set to ${role}`)
      invalidateUsers(qc)
    },
    onError: showApiError,
  })
}

export function useApproveUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: string) =>
      unwrap(await api.POST("/api/v1/admin/users/{user_id}/approve", { params: { path: { user_id: userId } } })),
    onSuccess: () => {
      toast.success("User approved")
      invalidateUsers(qc)
    },
    onError: showApiError,
  })
}

export function useDeleteUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: string) =>
      unwrap(await api.DELETE("/api/v1/admin/users/{user_id}", { params: { path: { user_id: userId } } })),
    onSuccess: () => {
      toast.success("User deleted")
      invalidateUsers(qc)
    },
    onError: showApiError,
  })
}

// ---------- Agent ----------

export function useAgentSessions(enabled = true) {
  return useQuery({
    queryKey: ["agent-sessions"],
    queryFn: async () => unwrap(await api.GET("/api/v1/agent/sessions/", {})),
    enabled,
    staleTime: 5000,
  })
}

export function useAgentMessages(sessionId: string | undefined) {
  return useQuery({
    queryKey: ["agent-messages", sessionId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/agent/sessions/{session_id}/messages", {
          params: { path: { session_id: sessionId! } },
        }),
      ),
    enabled: !!sessionId,
    staleTime: 5000,
  })
}

export function useCreateAgentSession() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (name?: string) =>
      unwrap(await api.POST("/api/v1/agent/sessions/", { body: { name: name ?? "New session" } })),
    onSuccess: (session) => {
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
      navigate(`/assistant/${session.id}`)
    },
    onError: showApiError,
  })
}

export function useDeleteAgentSession() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: id } },
        }),
      ),
    onSuccess: (_data, id) => {
      qc.removeQueries({ queryKey: ["agent-messages", id] })
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
    },
    onError: showApiError,
  })
}

export function useSendAgentMessage(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (content: string) =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/messages", {
          params: { path: { session_id: sessionId } },
          body: { content },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["agent-messages", sessionId] })
    },
    onError: showApiError,
  })
}

// ---------- Shared error toast ----------

export function showApiError(error: unknown) {
  if (error instanceof ApiError && error.isDemoReadonly) {
    toast.warning("Demo deployment is read-only")
    return
  }
  toast.error(error instanceof Error ? error.message : String(error))
}
