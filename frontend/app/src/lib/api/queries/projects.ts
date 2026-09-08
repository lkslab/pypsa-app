/**
 * Projects: their metadata, workdir tree, workflow diffs, and membership.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { useNavigate } from "react-router"
import { revealTasks } from "@/stores/shell"
import { closeDeletedTab, removeProjectTabs } from "@/stores/tabs"
import { runTask } from "../tasks"
import {
  api,
  ApiError,
  unwrap,
  type ProjectContentsResponse,
  type ProjectCreate,
  type ProjectListResponse,
  type ProjectRegisterRequest,
  type ProjectUpdate,
  type TaskQueuedResponse,
} from "../client"
import { invalidateNetworkLists, invalidateProjectLists, invalidateRunLists, keys } from "./keys"
import { showApiError, visibilityMessage, type FilterAst } from "./shared"

export interface ProjectListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  filter_q?: string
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
    queryKey: keys.projectsList(params),
    queryFn: async () => unwrap(await api.GET("/api/v1/projects/", { params: { query: params } })),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })
}

export function useProject(id: string | undefined) {
  return useQuery({
    queryKey: keys.project(id),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/projects/{project_id}", { params: { path: { project_id: id! } } })),
    enabled: !!id,
    staleTime: 60_000,
  })
}

/** What a project holds, the delete's blast radius and the project outline. */
export function useProjectContents(id: string | undefined) {
  return useQuery({
    queryKey: keys.projectContents(id),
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
    queryKey: keys.projectWorkdir(projectId, path),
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

/** A file's text is capped at this many bytes; past it the viewer says so. */
export const WORKDIR_FILE_TEXT_MAX = 2 * 1024 * 1024

export interface WorkdirFileText {
  text: string
  /** The response was cut at WORKDIR_FILE_TEXT_MAX bytes. */
  truncated: boolean
}

/**
 * One workdir file as plain text, for the file tab. The route streams the
 * whole file, so the reader stops at the cap rather than holding a multi-GB
 * results file in memory.
 */
export function useWorkdirFileText(projectId: string | undefined, path: string) {
  return useQuery({
    queryKey: keys.projectWorkdirFile(projectId, path),
    queryFn: async (): Promise<WorkdirFileText> => {
      const res = await api.GET("/api/v1/projects/{project_id}/workdir/{path}", {
        params: { path: { project_id: projectId!, path }, query: { format: "text" } },
        parseAs: "stream",
      })
      if (res.error !== undefined || !res.response.ok) {
        const err = res.error as { detail?: unknown } | undefined
        const detail = err?.detail ?? res.response.statusText
        throw new ApiError(res.response.status, typeof detail === "string" ? detail : JSON.stringify(detail))
      }
      if (!res.response.body) throw new ApiError(res.response.status, "Empty response body")
      const reader = res.response.body.getReader()
      const decoder = new TextDecoder()
      let text = ""
      let read = 0
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        read += value.byteLength
        text += decoder.decode(value, { stream: true })
        if (read >= WORKDIR_FILE_TEXT_MAX) {
          await reader.cancel()
          return { text, truncated: true }
        }
      }
      return { text: text + decoder.decode(), truncated: false }
    },
    enabled: !!projectId && !!path,
    staleTime: 5000,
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
      qc.invalidateQueries({ queryKey: keys.projectContents(projectId) })
      // The promoted .nc lands under networks/, so the tree it came from is now stale.
      qc.invalidateQueries({ queryKey: keys.projectWorkdirRoot(projectId) })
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
    queryKey: keys.projectDiff(projectId),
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
    queryKey: keys.projectDiffFile(projectId, path, from, to),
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
    queryKey: keys.projectConfigDeviations(projectId, configfile),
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
 * Provisions a project's workspace with the server's default workflow. An
 * imperative call like `createAgentSession`, not a hook, since the launcher
 * fires it without waiting and reports its own failure.
 */
export async function createProjectWorkspace(projectId: string): Promise<void> {
  unwrap(
    await api.POST("/api/v1/projects/{project_id}/workspace", {
      params: { path: { project_id: projectId } },
      body: {},
    }),
  )
}

/**
 * Lists one directory's children for the picker, local mode only. Not cached,
 * since the filesystem changes under us. Undefined path means the working directory.
 */
export function useBrowseDirectory(path: string | undefined) {
  return useQuery({
    queryKey: keys.fsBrowse(path),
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
      qc.invalidateQueries({ queryKey: keys.project(id) })
      invalidateProjectLists(qc)
      // Members inherit the project's reach, so every list holding one is stale.
      invalidateNetworkLists(qc)
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: keys.reports() })
      qc.invalidateQueries({ queryKey: keys.agentSessions() })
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
      const contents = qc.getQueryData<ProjectContentsResponse>(keys.projectContents(id))
      for (const n of contents?.networks ?? []) closeDeletedTab({ kind: "network", networkId: n.id })
      for (const r of contents?.reports ?? []) closeDeletedTab({ kind: "report", reportId: r.id })
      // The workspace itself is gone, blob and all.
      removeProjectTabs(id)
      qc.removeQueries({ queryKey: keys.project(id) })
      invalidateProjectLists(qc)
      invalidateNetworkLists(qc)
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: keys.reports() })
      qc.invalidateQueries({ queryKey: keys.agentSessions() })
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
      if (kind !== "session")
        qc.invalidateQueries({ queryKey: kind === "network" ? keys.network(id) : keys.run(id) })
      invalidateNetworkLists(qc)
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: keys.reports() })
      qc.invalidateQueries({ queryKey: keys.agentSessions() })
      qc.invalidateQueries({ queryKey: keys.projectRoot() })
    },
    onError: showApiError,
  })
}
