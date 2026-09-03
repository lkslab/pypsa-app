/**
 * The cached reads and writes of the domain — networks, components, reports,
 * runs, users. A component calls a hook and reads isPending; it never picks an
 * invalidation key or catches an ApiError itself. Mutations declare their own
 * invalidations, their success toast and `onError: showApiError`.
 *
 * Three kinds of call deliberately stay outside, because react-query's cache is
 * not what they need:
 *   - session bootstrap (stores/auth.tsx) branches on auth_enabled, and 401 for
 *     an anonymous session in server mode, to decide the app's mode before any of
 *     this exists;
 *   - composite readers (features/reports/data.ts) fan out several requests
 *     and reshape them, then hand the result to a hook here or to their own
 *     useQuery;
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
import { revealTasks } from "@/stores/shell"
import { closeDeletedTab, removeProjectTabs, tabKey } from "@/stores/tabs"
import { humanize } from "@/lib/format"
import { queryClient } from "./query-client"
import { runTask } from "./tasks"
import {
  api,
  ApiError,
  unwrap,
  type AgentLLMSettingsUpdate,
  unwrapVoid,
  type AgentSessionCreate,
  type AgentSessionResponse,
  type LoginRequest,
  type NetworkListResponse,
  type ProjectContentsResponse,
  type ProjectCreate,
  type ProjectListResponse,
  type ProjectRegisterRequest,
  type ProjectUpdate,
  type RegisterRequest,
  type ReportResponse,
  type ReportUpdate,
  type RunCreate,
  type RunListResponse,
  type ServiceAccountCreate,
  type SetupRequest,
  type TaskQueuedResponse,
  type UserCreate,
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
 * The three auth pages (login, register, setup) render their own inline error and
 * redirect themselves on success, so these hooks add no toast and no `onError`,
 * just `mutateAsync` to await and `isPending` to disable the submit button.
 */
export function useLogin() {
  return useMutation({
    mutationFn: async (body: LoginRequest) => unwrap(await api.POST("/api/v1/auth/login", { body })),
  })
}

export function useRegister() {
  return useMutation({
    mutationFn: async (body: RegisterRequest) =>
      unwrap(await api.POST("/api/v1/auth/register", { body })),
  })
}

export function useSetup() {
  return useMutation({
    mutationFn: async (body: SetupRequest) => unwrap(await api.POST("/api/v1/auth/setup", { body })),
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

export function useNetworks(params: NetworkListParams, enabled = true) {
  return useQuery<NetworkListResponse>({
    queryKey: ["networks", params],
    queryFn: async () => unwrap(await api.GET("/api/v1/networks/", { params: { query: params } })),
    enabled,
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
    onSuccess: (_data, { id, visibility }) => {
      // Visibility is security-relevant and the only on-screen trace is a 14px
      // icon in a row, so say what changed. A rename already shows in the row
      // and the tab, so it does not.
      if (visibility) toast.success(visibilityMessage("Network", visibility))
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
          ? { action: { label: "Open network", onClick: () => navigate(`/networks/${id}`) } }
          : undefined,
      )
    },
    onError: showApiError,
  })
}

/** Adopts a `.nc` file where it lies, local mode only. No copy, no task, resolves with the network itself. */
export function useRegisterNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (path: string) =>
      unwrap(await api.POST("/api/v1/networks/register", { body: { path } })),
    onSuccess: () => {
      toast.success("Network registered")
      invalidateNetworkLists(qc)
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

// ---------- Map ----------

/**
 * One bus carrier's locations and branches for the map lens. Cached forever
 * per carrier, like useRunConfig, since the record behind it never changes
 * shape mid-session, so a stale cache is never wrong, only refetched by
 * carrier switches and cache eviction.
 */
export function useMapGeo(networkId: string | undefined, carrier: string | undefined) {
  return useQuery({
    queryKey: ["map-geo", networkId, carrier ?? ""],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/map", {
          params: { path: { network_id: networkId! }, query: { carrier: carrier || undefined } },
        }),
      ),
    enabled: !!networkId,
    staleTime: Infinity,
  })
}

// ---------- Projects ----------

export interface ProjectListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  filter_q?: string
}

const invalidateProjectLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: ["projects"] })
}

/** Filter value that scopes a network or run list to one project. */
export const projectFilterQ = (projectId: string) =>
  JSON.stringify({ type: "in", field: "project", values: [projectId] } satisfies FilterAst)

/**
 * Params for the consumers that only need names: the project facet, the project
 * column, the assign menu. One shared cache entry rather than one per surface.
 */
export const PROJECT_NAME_LOOKUP: ProjectListParams = { limit: 100, sort_by: "name", sort_dir: "asc" }

export function useProjects(params: ProjectListParams = PROJECT_NAME_LOOKUP) {
  return useQuery<ProjectListResponse>({
    queryKey: ["projects", params],
    queryFn: async () => unwrap(await api.GET("/api/v1/projects/", { params: { query: params } })),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })
}

export function useProject(id: string | undefined) {
  return useQuery({
    queryKey: ["project", id],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/projects/{project_id}", { params: { path: { project_id: id! } } })),
    enabled: !!id,
    staleTime: 60_000,
  })
}

/** What a project holds, the delete's blast radius and the project outline. */
export function useProjectContents(id: string | undefined) {
  return useQuery({
    queryKey: ["project", id, "contents"],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/contents", {
          params: { path: { project_id: id! } },
        }),
      ),
    enabled: !!id,
    staleTime: 30_000,
  })
}

/**
 * One directory of the project workdir, `""` for the root. The tree mounts one
 * query per expanded directory, so a run page mounting with `live` polls exactly
 * the directories on screen, at the same cadence the run itself polls.
 */
export function useWorkdirDir(projectId: string | undefined, path: string, live = false) {
  return useQuery({
    queryKey: ["project", projectId, "workdir", path],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/workdir", {
          params: { path: { project_id: projectId! }, query: { path } },
        }),
      ),
    enabled: !!projectId,
    refetchInterval: live ? 5000 : false,
    staleTime: 30_000,
  })
}

/**
 * Promote a produced workdir file into a project-owned network. The new network
 * joins the lists and the project contents, both on screen already, so there is
 * nothing left for a toast to say.
 */
export function usePromoteNetwork(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: { path: string; run_id?: string }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/promote", {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => {
      invalidateNetworkLists(qc)
      qc.invalidateQueries({ queryKey: ["project", projectId, "contents"] })
      // The promoted .nc lands under networks/, so the tree it came from is now stale.
      qc.invalidateQueries({ queryKey: ["project", projectId, "workdir"] })
    },
    onError: showApiError,
  })
}

/**
 * The cumulative workflow diff against the ground-truth pin. A project with no
 * workspace yet answers 404, a definitive "none" that is not retried.
 */
export function useProjectDiff(projectId: string | undefined) {
  return useQuery({
    queryKey: ["project", projectId, "diff"],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/diff", {
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 1,
  })
}

/**
 * One file's unified patch, fetched against the summary's tree pair so the
 * rendered hunks match the listed counts. Cached forever since the pinned trees
 * never change under it.
 */
export function useProjectDiffPatch(
  projectId: string | undefined,
  path: string | undefined,
  from: string | undefined,
  to: string | undefined,
) {
  return useQuery({
    queryKey: ["project", projectId, "diff-file", path, from, to],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/diff/file", {
          params: { path: { project_id: projectId! }, query: { path: path!, from: from!, to: to! } },
          parseAs: "text",
        }),
      ),
    enabled: !!projectId && !!path && !!from && !!to,
    staleTime: Infinity,
  })
}

/**
 * The semantic diff of a project's live workflow tree against stock defaults, for
 * one chosen config file. Only runs with a configfile picked. A project with no
 * pin or default config answers 404, a definitive "none" that is not retried.
 */
export function useProjectConfigDeviations(
  projectId: string | undefined,
  configfile: string | undefined,
) {
  return useQuery({
    queryKey: ["project", projectId, "config-deviations", configfile],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/config/deviations", {
          params: { path: { project_id: projectId! }, query: { configfile: configfile! } },
        }),
      ),
    enabled: !!projectId && !!configfile,
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 1,
  })
}

export function useCreateProject() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: ProjectCreate) => unwrap(await api.POST("/api/v1/projects/", { body })),
    onSuccess: () => {
      toast.success("Project created")
      invalidateProjectLists(qc)
    },
    onError: showApiError,
  })
}

/**
 * Lists one directory's children for the picker, local mode only. Not cached,
 * since the filesystem changes under us. Undefined path means the working directory.
 */
export function useBrowseDirectory(path: string | undefined) {
  return useQuery({
    queryKey: ["fs-browse", path],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/projects/browse", { params: { query: { path } } })),
    // Keeps the previous listing on screen while the next loads, so navigating doesn't blank the picker.
    placeholderData: keepPreviousData,
    staleTime: 0,
  })
}

/** The new project's id, returned by a finished clone-and-register task. */
type RegisterCloneResult = { data?: string } | null

/**
 * Registers a local directory as a project, local mode only. No workflow means an
 * existing checkout and resolves immediately, a workflow means a clone first,
 * through the task machinery. Either way resolves with the project id.
 */
export function useRegisterProject() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (body: ProjectRegisterRequest): Promise<string | undefined> => {
      if (!body.workflow) {
        const project = unwrap(await api.POST("/api/v1/projects/register", { body }))
        // The schema's union covers both statuses, this is the 201 branch.
        return "id" in project ? project.id : undefined
      }
      revealTasks()
      const result = await runTask<RegisterCloneResult>(`Clone into ${body.path}`, async () =>
        // The 202 branch.
        unwrap(await api.POST("/api/v1/projects/register", { body })) as TaskQueuedResponse,
      )
      return result?.data
    },
    onSuccess: (id) => {
      invalidateProjectLists(qc)
      // Offered, not forced, a clone can land long after the dialog closed.
      toast.success(
        "Project registered",
        id
          ? { action: { label: "Open project", onClick: () => navigate(`/projects/${id}`) } }
          : undefined,
      )
    },
    onError: showApiError,
  })
}

export function useUpdateProject(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: ProjectUpdate) =>
      unwrap(await api.PATCH("/api/v1/projects/{project_id}", { params: { path: { project_id: id } }, body })),
    onSuccess: (_data, body) => {
      // Visibility reaches every object in the project, so it gets its own word.
      // A rename or other field edit is already visible on the project page, so
      // only the visibility change, invisible anywhere else, gets a toast.
      if (body.visibility) toast.success(visibilityMessage("Project", body.visibility))
      qc.invalidateQueries({ queryKey: ["project", id] })
      invalidateProjectLists(qc)
      // Members inherit the project's reach, so every list holding one is stale.
      invalidateNetworkLists(qc)
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: ["reports"] })
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
    },
    onError: showApiError,
  })
}

/**
 * Delete a project and everything in it. Every member list loses rows, so all of
 * them are invalidated rather than the project list alone, and the tabs pointing
 * at what is gone are closed. The contents the delete dialog already read say
 * which ones those are.
 */
export function useDeleteProject() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.DELETE("/api/v1/projects/{project_id}", { params: { path: { project_id: id } } })),
    onSuccess: (data, id) => {
      // The server knows whether this was a delete or an unregister, so the message comes from it.
      toast.success(data.message)
      const contents = qc.getQueryData<ProjectContentsResponse>(["project", id, "contents"])
      for (const n of contents?.networks ?? []) closeDeletedTab({ kind: "network", networkId: n.id })
      for (const r of contents?.reports ?? []) closeDeletedTab({ kind: "report", reportId: r.id })
      // The workspace itself is gone, blob and all.
      removeProjectTabs(id)
      qc.removeQueries({ queryKey: ["project", id] })
      invalidateProjectLists(qc)
      invalidateNetworkLists(qc)
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: ["reports"] })
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
    },
    onError: showApiError,
  })
}

/**
 * The kinds of object this control can file. A report is created into its
 * project and never moves, so it is not one of them.
 */
export type ProjectMemberKind = "network" | "run" | "session"

export interface AssignProjectVars {
  kind: ProjectMemberKind
  id: string
  /** The project to file the object under, or null to detach it. */
  projectId: string | null
}

/**
 * Attach, move or detach one object. Every kind takes the same field, so one
 * control serves them all instead of a mutation per call site. The object's
 * reach changes with the project, so every member list is invalidated.
 */
export function useAssignProject() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ kind, id, projectId }: AssignProjectVars) => {
      const project_id = projectId
      if (kind === "network")
        return unwrap(
          await api.PATCH("/api/v1/networks/{network_id}", {
            params: { path: { network_id: id } },
            body: { project_id },
          }),
        )
      if (kind === "run")
        return unwrap(
          await api.PATCH("/api/v1/runs/{run_id}", {
            params: { path: { run_id: id } },
            body: { project_id },
          }),
        )
      return unwrap(
        await api.PATCH("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: id } },
          body: { project_id },
        }),
      )
    },
    onSuccess: (_data, { kind, id }) => {
      // The object's row moves or disappears from the list right in front of the
      // control that made the change, so a toast would only repeat it.
      // Sessions have no per-id key, so the list invalidation below is theirs.
      if (kind !== "session") qc.invalidateQueries({ queryKey: [kind, id] })
      invalidateNetworkLists(qc)
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: ["reports"] })
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
      qc.invalidateQueries({ queryKey: ["project"] })
    },
    onError: showApiError,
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

/**
 * Every report the caller may read, detached ones included. The list endpoint
 * neither pages nor sorts, but it does filter, so the facets go to the server
 * the same way the other lists send theirs.
 */
export function useAllReports(filter_q?: string) {
  return useQuery({
    queryKey: ["reports", "all", filter_q ?? null],
    queryFn: async () => unwrap(await api.GET("/api/v1/reports/", { params: { query: { filter_q } } })),
    placeholderData: keepPreviousData,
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
          content: networkIds.length ? undefined : { sections: [] },
        },
      }),
    )
    queryClient.setQueryData(["report", report.id], report)
    void queryClient.invalidateQueries({ queryKey: ["reports"] })
    await queryClient.invalidateQueries({ queryKey: ["project", projectId, "contents"] })
    toast.success("Report created")
    return report
  } catch (error) {
    showApiError(error)
    return undefined
  }
}

// ---------- Runs ----------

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
/**
 * The config file snapshot captured when a run was created. It never changes, so
 * it is cached forever, and a run predating snapshots answers 404, which is a
 * definitive "none" rather than a transient error and so is not retried.
 */
export function useRunConfig(id: string | undefined) {
  return useQuery({
    queryKey: ["run-config", id],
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
    queryKey: ["run", id, "config-deviations"],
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
    queryKey: ["run-workflow", id],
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
        // The project is now pinned, so a dialog still open on this project has to
        // see it before any retry — otherwise a retry re-POSTs the workspace and
        // the backend 409s on the now-existing pin.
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
    failed: ["FAILED", "CRASHED"].includes(runs[0]?.status ?? ""),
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
      toast.success(
        role === "pending" ? "Access revoked, user set to pending" : `Role set to ${humanize(role)}`,
      )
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

export function useCreateUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: UserCreate) => unwrap(await api.POST("/api/v1/admin/users", { body })),
    onSuccess: (user) => {
      toast.success(`User “${user.username}” created`)
      invalidateUsers(qc)
    },
    onError: showApiError,
  })
}

export function useResetUserPassword() {
  return useMutation({
    mutationFn: async ({ userId, password }: { userId: string; password: string }) =>
      unwrapVoid(
        await api.POST("/api/v1/admin/users/{user_id}/reset-password", {
          params: { path: { user_id: userId } },
          body: { password },
        }),
      ),
    onSuccess: () => toast.success("Password reset"),
    onError: showApiError,
  })
}

/**
 * Deactivate sets the account back to pending. It doubles as "reject" for a
 * pending signup, and comes back 409 when it would remove the last admin.
 */
export function useDeactivateUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: string) =>
      unwrapVoid(await api.POST("/api/v1/admin/users/{user_id}/deactivate", { params: { path: { user_id: userId } } })),
    onSuccess: () => {
      toast.success("Access revoked, user set to pending")
      invalidateUsers(qc)
    },
    onError: showApiError,
  })
}

/** A signed-in user changing their own password. 403 on a wrong current password. */
export function useChangePassword() {
  return useMutation({
    mutationFn: async (body: { current_password: string; new_password: string }) =>
      unwrapVoid(await api.PUT("/api/v1/auth/password", { body })),
    onSuccess: () => toast.success("Password changed"),
    onError: showApiError,
  })
}

// ---------- Admin service accounts ----------

const invalidateServiceAccounts = (qc: ReturnType<typeof useQueryClient>) =>
  qc.invalidateQueries({ queryKey: ["admin", "service-accounts"] })

export function useServiceAccounts() {
  return useQuery({
    queryKey: ["admin", "service-accounts"],
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/service-accounts")),
  })
}

/**
 * The returned token is shown once and never again, so the caller reads it off the
 * mutation result rather than any list. The dialog displays the token itself, and
 * the toast here only confirms the account was created.
 */
export function useCreateServiceAccount() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: ServiceAccountCreate) =>
      unwrap(await api.POST("/api/v1/admin/service-accounts", { body })),
    onSuccess: () => {
      toast.success("Service account created")
      invalidateServiceAccounts(qc)
    },
    onError: showApiError,
  })
}

export function useSetServiceAccountBackends() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, backendIds }: { id: string; backendIds: string[] }) =>
      unwrapVoid(
        await api.PUT("/api/v1/admin/service-accounts/{account_id}/backends", {
          params: { path: { account_id: id } },
          body: { backend_ids: backendIds },
        }),
      ),
    onSuccess: () => {
      // The dialog's own checkbox list already shows the new selection.
      invalidateServiceAccounts(qc)
    },
    onError: showApiError,
  })
}

export function useDeleteServiceAccount() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/admin/service-accounts/{account_id}", {
          params: { path: { account_id: id } },
        }),
      ),
    onSuccess: () => {
      toast.success("Service account deleted")
      invalidateServiceAccounts(qc)
    },
    onError: showApiError,
  })
}

// ---------- Agent ----------

/** The session list, optionally narrowed by a filter AST (the project facet). */
export function useAgentSessions(filterQ?: string, enabled = true) {
  return useQuery({
    queryKey: ["agent-sessions", filterQ ?? null],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/agent/sessions/", { params: { query: { filter_q: filterQ } } })),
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

export interface CreateAgentSessionOptions {
  /** Files the new session under a project, scoping what the agent can reach. */
  projectId: string
  /** Where the caller opens the session. The assistant has no page of its own. */
  onCreated: (session: AgentSessionResponse) => void
}

export function useCreateAgentSession({ projectId, onCreated }: CreateAgentSessionOptions) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (name?: string) =>
      // An omitted name takes the server's default. The generated type marks
      // fields with a default as required, so the partial body needs the cast.
      unwrap(
        await api.POST("/api/v1/agent/sessions/", {
          body: { ...(name ? { name } : {}), project_id: projectId } as AgentSessionCreate,
        }),
      ),
    onSuccess: (session) => {
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
      onCreated(session)
      toast.success("Chat started")
    },
    onError: showApiError,
  })
}

/**
 * Create a session imperatively. The new-chat launcher only learns the project
 * id once the project exists, so it cannot hand one to the hook above. Errors
 * reach the caller, which decides what to do with a project it cannot fill.
 */
export async function createAgentSession(projectId: string): Promise<AgentSessionResponse> {
  const session = unwrap(
    await api.POST("/api/v1/agent/sessions/", {
      body: { project_id: projectId } as AgentSessionCreate,
    }),
  )
  void queryClient.invalidateQueries({ queryKey: ["agent-sessions"] })
  return session
}

/** Partial session patch. `name` takes no null, a rename cannot clear it. */
export interface AgentSessionPatch {
  model?: string | null
  name?: string
}

export function useUpdateAgentSession(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (patch: AgentSessionPatch) =>
      unwrap(
        await api.PATCH("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: sessionId } },
          body: patch,
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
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
      toast.success("Chat deleted")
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

export function useCancelAgentSession(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/cancel", {
          params: { path: { session_id: sessionId } },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["agent-messages", sessionId] })
    },
    onError: showApiError,
  })
}

// ---------- Settings ----------

/** The assistant's LLM config, editable only in local mode. */
export function useAgentLLMSettings() {
  return useQuery({
    queryKey: ["settings", "agent-llm"],
    queryFn: async () => unwrap(await api.GET("/api/v1/settings/agent-llm")),
    staleTime: 60_000,
  })
}

/**
 * Save the assistant's LLM config. A null field clears its DB override. The
 * version query carries the agent capability, so it is invalidated too and the
 * chat UI appears once a model is configured, without a reload.
 */
export function useUpdateAgentLLMSettings() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: AgentLLMSettingsUpdate) =>
      unwrap(await api.PUT("/api/v1/settings/agent-llm", { body })),
    onSuccess: () => {
      // The settings form itself reflects the saved values once it refetches.
      qc.invalidateQueries({ queryKey: ["settings", "agent-llm"] })
      qc.invalidateQueries({ queryKey: ["version"] })
    },
    onError: showApiError,
  })
}

// ---------- Shared error toast ----------

export function showApiError(error: unknown) {
  toast.error(error instanceof Error ? error.message : String(error))
}
