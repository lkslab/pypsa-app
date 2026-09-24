/**
 * Projects: their metadata, workdir tree, workflow diffs, and membership.
 */
import { useEffect, useRef } from "react"
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { useNavigate } from "react-router"
import { ROLE_LABEL, type ProjectRole } from "@/lib/roles"
import { closeDeletedTab, removeProjectTabs } from "@/stores/tabs"
import { encodeUrlPath } from "@/lib/url-path"
import { queryClient } from "../query-client"
import { runTask } from "../tasks"
import {
  api,
  ApiError,
  unwrap,
  unwrapVoid,
  type FigureMetaResponse,
  type MemberLookupResponse,
  type ProjectContentsResponse,
  type ProjectCreate,
  type ProjectListResponse,
  type ProjectMemberListResponse,
  type ProjectMemberResponse,
  type ProjectRegisterRequest,
  type ProjectUpdate,
  type UserPublicResponse,
} from "../client"
import { invalidateNetworkLists, invalidateProjectLists, invalidateRunLists, keys } from "./keys"
import { showApiError, type FilterAst } from "./shared"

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

/**
 * A project's workflow clone status, one of absent, cloning, ready or failed.
 * Polls every 2s while cloning, off otherwise, so the overview's empty-state
 * form and read-only row track a clone landing without a manual refresh. When
 * a poll observes cloning flip to ready, the project itself is invalidated
 * too, since that is when its own workflow_url/workflow_sha actually land.
 */
export function useWorkflowStatus(projectId: string) {
  const qc = useQueryClient()
  const query = useQuery({
    queryKey: keys.workflowStatus(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/workflow", {
          params: { path: { project_id: projectId } },
        }),
      ),
    refetchInterval: (query) => (query.state.data?.status === "cloning" ? 2000 : false),
  })

  const prevStatus = useRef(query.data?.status)
  useEffect(() => {
    if (prevStatus.current === "cloning" && query.data?.status === "ready") {
      qc.invalidateQueries({ queryKey: keys.project(projectId) })
    }
    prevStatus.current = query.data?.status
  }, [query.data?.status, projectId, qc])

  return query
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
 * A workdir file's own content, `?format=text` inline, the same route
 * `WorkdirTree.tsx`'s download link points at, read here instead of downloaded.
 * `{path}` can itself hold slashes (a nested file), which openapi-fetch's
 * default path serializer would otherwise percent-encode into `%2F`. The
 * override below encodes each segment on its own instead, the same
 * per-segment convention that link's `downloadHref` uses. The schema types
 * the 200 body as a bare `unknown` (FastAPI/OpenAPI has no vocabulary for a
 * `StreamingResponse`'s real `text/plain` content), so the cast is unchecked
 * the same way `useProjectFigure`'s passthrough is.
 */
export function useWorkdirFile(projectId: string | undefined, path: string | undefined) {
  return useQuery({
    queryKey: keys.projectWorkdirFile(projectId, path),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/workdir/{path}", {
          params: {
            path: { project_id: projectId!, path: path! },
            query: { format: "text" },
          },
          parseAs: "text",
          pathSerializer: (pathname, pathParams) =>
            pathname
              .replace("{project_id}", encodeURIComponent(String(pathParams.project_id)))
              .replace("{path}", encodeUrlPath(String(pathParams.path))),
        }),
      ) as string,
    enabled: !!projectId && !!path,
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
 * Clone a workflow into a project's empty workdir, the overview empty-state
 * form's action. `workflow` is a git URL, the form never sends the agent's
 * default (`null`). Invalidates the workflow status so the queued clone
 * (`cloning`) shows right away, and also invalidates the project, though it
 * is usually a no-op this early since the clone has not landed yet. The
 * project row's own workflow_url/workflow_sha only change once it does,
 * which `useWorkflowStatus`'s own cloning-to-ready transition invalidates
 * again.
 */
export function useCloneWorkflow(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: { workflow: string | null; ref?: string }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/workflow", {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workflowStatus(projectId) })
      qc.invalidateQueries({ queryKey: keys.project(projectId) })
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
 * A project's figure bundles, newest-updated first as the route itself
 * orders them, for the Figure slash item's picker (`InsertFigureDialog`).
 */
export function useProjectFigures(projectId: string | undefined) {
  return useQuery({
    queryKey: keys.projectFigures(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/figures", {
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
  })
}

/**
 * A project figure bundle's `figure.json`. Served verbatim, with no
 * server-side validation until phase 3 writes (and validates) the bundle for
 * real, so the caller casts to `FigureSpec` unchecked, and `FigureNodeView`
 * wraps its `bindFigure` call accordingly. Bundles are hand-placed until
 * then, so 404 is a real, non-retried outcome (`FigureNodeView`'s
 * "unavailable" placeholder) rather than a transient failure, same retry
 * rule as `useProjectDiff` above.
 */
export function useProjectFigure(projectId: string | undefined, figureId: string | undefined) {
  return useQuery({
    queryKey: keys.projectFigure(projectId, figureId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/figures/{figure_id}/figure.json", {
          params: { path: { project_id: projectId!, figure_id: figureId! } },
        }),
      ),
    enabled: !!projectId && !!figureId,
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 1,
  })
}

/**
 * A project figure bundle's `meta.json`: title, subtitle, caption, source and the networks it
 * was drawn from. Same passthrough-cast and retry rule as `useProjectFigure` above, the two are
 * always fetched together (`FigureChart`) for the same bundle.
 */
export function useProjectFigureMeta(projectId: string | undefined, figureId: string | undefined) {
  return useQuery({
    queryKey: keys.projectFigureMeta(projectId, figureId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/figures/{figure_id}/meta.json", {
          params: { path: { project_id: projectId!, figure_id: figureId! } },
        }),
      ) as FigureMetaResponse,
    enabled: !!projectId && !!figureId,
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 1,
  })
}

/**
 * Queue a rerun of a bundle's stored script, the human pill's Regenerate. Plain async rather
 * than a mutation hook, so a caller owns its own pending state (`useMutation` wrapping this).
 * Once the task settles, both the bundle's `figure.json` and its `meta.json` are stale, and invalidating
 * `projectFigure` alone covers both, `projectFigureMeta`'s key is nested under it, so the
 * default prefix match already reaches it. `projectFigures` is a separate key (list vs. one
 * bundle), invalidated alongside it since a regenerate can change the title, subtitle or
 * networks the picker's list shows for this bundle.
 */
export async function regenerateProjectFigure(projectId: string, figureId: string): Promise<void> {
  await runTask(async () =>
    unwrap(
      await api.POST("/api/v1/projects/{project_id}/figures/{figure_id}/regenerate", {
        params: { path: { project_id: projectId, figure_id: figureId } },
      }),
    ),
  )
  queryClient.invalidateQueries({ queryKey: keys.projectFigure(projectId, figureId) })
  queryClient.invalidateQueries({ queryKey: keys.projectFigures(projectId) })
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

/**
 * Registers an existing checkout as a project, local mode only. Synchronous,
 * the directory must already be a git checkout, so this resolves with the
 * project straight away, no task machinery.
 */
export function useRegisterProject() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (body: ProjectRegisterRequest) =>
      unwrap(await api.POST("/api/v1/projects/register", { body })),
    onSuccess: (project) => {
      invalidateProjectLists(qc)
      toast.success("Project registered", {
        action: { label: "Open project", onClick: () => navigate(`/projects/${project.id}`) },
      })
    },
    onError: showApiError,
  })
}

export function useUpdateProject(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: ProjectUpdate) =>
      unwrap(await api.PATCH("/api/v1/projects/{project_id}", { params: { path: { project_id: id } }, body })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.project(id) })
      invalidateProjectLists(qc)
      // instance_visible reaches every object in the project, so every list
      // holding one is stale too.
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

// ---------- Membership ----------

const invalidateMembership = (qc: ReturnType<typeof useQueryClient>, projectId: string) => {
  // projectMembers is a prefix of every memberLookup key, so this also drops cached searches.
  qc.invalidateQueries({ queryKey: keys.projectMembers(projectId) })
  qc.invalidateQueries({ queryKey: keys.project(projectId) })
}

export function useProjectMembers(projectId: string | undefined) {
  return useQuery<ProjectMemberListResponse>({
    queryKey: keys.projectMembers(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/members", {
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
  })
}

export function useAddMember(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: { user_id: string; role: ProjectRole }): Promise<ProjectMemberResponse> =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/members", {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: (member) => {
      toast.success(`Added ${member.user.username}`)
      invalidateMembership(qc, projectId)
    },
    onError: showApiError,
  })
}

export function useChangeMemberRole(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ userId, role }: { userId: string; role: ProjectRole }) =>
      unwrap(
        await api.PATCH("/api/v1/projects/{project_id}/members/{user_id}", {
          params: { path: { project_id: projectId, user_id: userId } },
          body: { role },
        }),
      ),
    onSuccess: (_data, { role }) => {
      toast.success(`Role set to ${ROLE_LABEL[role]}`)
      invalidateMembership(qc, projectId)
    },
    onError: showApiError,
  })
}

export function useRemoveMember(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/projects/{project_id}/members/{user_id}", {
          params: { path: { project_id: projectId, user_id: userId } },
        }),
      ),
    onSuccess: () => {
      toast.success("Member removed")
      invalidateMembership(qc, projectId)
    },
    onError: showApiError,
  })
}

async function lookupMemberResponse(projectId: string, q: string): Promise<MemberLookupResponse> {
  return unwrap(
    await api.GET("/api/v1/projects/{project_id}/members/lookup", {
      params: { path: { project_id: projectId }, query: { q } },
    }),
  )
}

/**
 * Users an owner's search box can offer to add. The substring-vs-exact behaviour
 * behind `q` is a settings-gated backend concern (`sharing.memberLookup`); this
 * hook just calls the endpoint the schema exposes either way and only fires past
 * two characters, so a single keystroke doesn't round-trip.
 */
export function useMemberLookup(projectId: string | undefined, q: string, enabled: boolean) {
  const trimmed = q.trim()
  return useQuery<MemberLookupResponse>({
    queryKey: keys.memberLookup(projectId, trimmed),
    queryFn: async () => lookupMemberResponse(projectId!, trimmed),
    enabled: enabled && !!projectId && trimmed.length >= 2,
    staleTime: 30_000,
  })
}

/**
 * Plain async lookup for the exact-entry path: a caller typing a full username or
 * email and pressing enter, which must resolve even when `sharing.memberLookup` is
 * off and the substring search behind the hook above never fires.
 */
export async function lookupMember(projectId: string, q: string): Promise<UserPublicResponse[]> {
  return (await lookupMemberResponse(projectId, q)).data
}
