/**
 * Projects: their metadata, workdir tree, workflow diffs, and membership.
 */
import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query"
import { useCallback } from "react"
import { toast } from "sonner"
import { useNavigate } from "react-router"
import { ROLE_LABEL } from "@/lib/roles"
import type { paths } from "../schema"
import { api, unwrap, unwrapVoid } from "../client"
import type {
  MemberLookupResponse,
  ProjectCreate,
  ProjectMemberListResponse,
  ProjectMemberResponse,
  ProjectRegisterRequest,
  ProjectUpdate,
  UserPublicResponse,
} from "../types"
import { agentKeys } from "./agent"
import { networkKeys } from "./networks"
import { reportKeys } from "./reports"
import { invalidateRunLists } from "./runs"
import { gated, showApiError, type FilterAst, type ReadOptions } from "./shared"

export type ProjectListParams = NonNullable<
  paths["/api/v1/projects/"]["get"]["parameters"]["query"]
>

export const projectKeys = {
  lists: () => ["projects"] as const,
  list: (params: ProjectListParams) => ["projects", params] as const,
  /** Every per-project query, across every id: the assign menu's blast radius. */
  root: () => ["project"] as const,
  detail: (id: string | undefined) => ["project", id] as const,
  contents: (id: string | undefined) => ["project", id, "contents"] as const,
  workdir: (projectId: string | undefined, path: string) =>
    ["project", projectId, "workdir", path] as const,
  /** The whole workdir tree of one project, every directory at once. */
  workdirRoot: (projectId: string) => ["project", projectId, "workdir"] as const,
  members: (id: string | undefined) => ["project", id, "members"] as const,
  /** One search's results, nested under the member list its own invalidation also covers. */
  memberLookup: (id: string | undefined, q: string) =>
    ["project", id, "members", "lookup", q] as const,
  fsBrowse: (path: string | undefined) => ["fs-browse", path] as const,
}

export const invalidateProjectLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: projectKeys.lists() })
}

/** Filter value that scopes a network or run list to one project. */
export const projectFilterQ = (projectId: string) =>
  JSON.stringify({ type: "in", field: "project", values: [projectId] } satisfies FilterAst)

/**
 * Params for the consumers that only need names, such as recent projects and the
 * palette. One shared cache entry rather than one per surface.
 */
export const PROJECT_NAME_LOOKUP: ProjectListParams = {
  limit: 100,
  sort_by: "name",
  sort_dir: "asc",
}

export const projectsQuery = (params: ProjectListParams = PROJECT_NAME_LOOKUP) =>
  queryOptions({
    queryKey: projectKeys.list(params),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/api/v1/projects/", { signal, params: { query: params } })),
    staleTime: 60_000,
  })

export function useProjects(params: ProjectListParams = PROJECT_NAME_LOOKUP, opts?: ReadOptions) {
  return useQuery({ ...projectsQuery(params), placeholderData: keepPreviousData, ...opts })
}

export const projectQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.detail(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}", {
          signal,
          params: { path: { project_id: id! } },
        }),
      ),
    enabled: !!id,
    staleTime: 60_000,
  })

export function useProject(id: string | undefined, opts?: ReadOptions) {
  const query = projectQuery(id)
  return useQuery({ ...query, ...gated(query, opts) })
}

export const projectContentsQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.contents(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/contents", {
          signal,
          params: { path: { project_id: id! } },
        }),
      ),
    enabled: !!id,
    staleTime: 30_000,
  })

/** What a project holds, the delete's blast radius and the project outline. */
export function useProjectContents(id: string | undefined, opts?: ReadOptions) {
  const query = projectContentsQuery(id)
  return useQuery({ ...query, ...gated(query, opts) })
}

export const workdirDirQuery = (projectId: string | undefined, path: string) =>
  queryOptions({
    queryKey: projectKeys.workdir(projectId, path),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/workdir", {
          signal,
          params: { path: { project_id: projectId! }, query: { path } },
        }),
      ),
    enabled: !!projectId,
    staleTime: 30_000,
  })

/** Poll every 5s while the run is live or a listing holds a filling entry. */
export const workdirPollInterval = (
  live: boolean,
  q: { state: { data?: { entries: { state: string }[] } } },
) => (live || q.state.data?.entries.some((e) => e.state === "filling") ? 5000 : false)

/**
 * One directory of the project workdir, `""` for the root. The tree mounts one
 * query per expanded directory, so a run page mounting with `live` polls exactly
 * the directories on screen, at the same cadence the run itself polls. A listing
 * holding a filling entry polls too, live or not, until the fill lands.
 */
export function useWorkdirDir(
  projectId: string | undefined,
  path: string,
  live = false,
  opts?: ReadOptions,
) {
  const query = workdirDirQuery(projectId, path)
  return useQuery({
    ...query,
    refetchInterval: (q) => workdirPollInterval(live, q),
    ...gated(query, opts),
  })
}

/** Refetch one workdir directory's listing, after a download answer said it changed. */
export function useRefetchWorkdirDir(projectId: string | undefined) {
  const qc = useQueryClient()
  return useCallback(
    (path: string) => qc.invalidateQueries({ queryKey: projectKeys.workdir(projectId, path) }),
    [qc, projectId],
  )
}

export function useCreateProject() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: ProjectCreate) =>
      unwrap(await api.POST("/api/v1/projects/", { body })),
    onSuccess: () => {
      toast.success("Project created")
      invalidateProjectLists(qc)
    },
    onError: showApiError,
  })
}

export const browseDirectoryQuery = (path: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.fsBrowse(path),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/api/v1/projects/browse", { signal, params: { query: { path } } })),
    staleTime: 0,
  })

/**
 * Lists one directory's children for the picker, local mode only. Not cached,
 * since the filesystem changes under us. Undefined path means the working directory.
 */
export function useBrowseDirectory(path: string | undefined, opts?: ReadOptions) {
  // Keeps the previous listing on screen while the next loads, so navigating doesn't blank the picker.
  return useQuery({ ...browseDirectoryQuery(path), placeholderData: keepPreviousData, ...opts })
}

/**
 * Registers an existing checkout as a project, local mode only. Synchronous,
 * the directory must already be a git checkout, so this resolves with the
 * project straight away.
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

/**
 * Opens a network file on this machine as a new project holding its converted
 * record, local mode only. The route is synchronous and writes nothing next to
 * the source, so this resolves with the project straight away.
 */
export function useOpenNetworkFile() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (path: string) =>
      unwrap(await api.POST("/api/v1/projects/open-file", { body: { path } })),
    onSuccess: (project) => {
      invalidateProjectLists(qc)
      toast.success("Network opened as a project", {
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
      unwrap(
        await api.PATCH("/api/v1/projects/{project_id}", {
          params: { path: { project_id: id } },
          body,
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: projectKeys.detail(id) })
      invalidateProjectLists(qc)
      // instance_visible reaches every object in the project, so every list
      // holding one is stale too.
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: reportKeys.lists() })
      qc.invalidateQueries({ queryKey: agentKeys.sessions() })
    },
    onError: showApiError,
  })
}

/**
 * Delete a project and everything in it. Every member list loses rows, so all of
 * them are invalidated rather than the project list alone.
 */
export function useDeleteProject() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/v1/projects/{project_id}", { params: { path: { project_id: id } } }),
      ),
    onSuccess: (data, id) => {
      // The server knows whether this was a delete or an unregister, so the message comes from it.
      toast.success(data.message)
      qc.removeQueries({ queryKey: projectKeys.detail(id) })
      qc.removeQueries({ queryKey: networkKeys.list(id) })
      qc.removeQueries({ queryKey: networkKeys.project(id) })
      invalidateProjectLists(qc)
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: reportKeys.lists() })
      qc.invalidateQueries({ queryKey: agentKeys.sessions() })
    },
    onError: showApiError,
  })
}

// ---------- Membership ----------

const invalidateMembership = (qc: ReturnType<typeof useQueryClient>, projectId: string) => {
  // members is a prefix of every memberLookup key, so this also drops cached searches.
  qc.invalidateQueries({ queryKey: projectKeys.members(projectId) })
  qc.invalidateQueries({ queryKey: projectKeys.detail(projectId) })
}

export const projectMembersQuery = (projectId: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.members(projectId),
    queryFn: async ({ signal }): Promise<ProjectMemberListResponse> =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/members", {
          signal,
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
  })

export function useProjectMembers(projectId: string | undefined, opts?: ReadOptions) {
  const query = projectMembersQuery(projectId)
  return useQuery({ ...query, ...gated(query, opts) })
}

type AddMemberBody = NonNullable<
  paths["/api/v1/projects/{project_id}/members"]["post"]["requestBody"]
>["content"]["application/json"]
type ChangeRoleBody = NonNullable<
  paths["/api/v1/projects/{project_id}/members/{user_id}"]["patch"]["requestBody"]
>["content"]["application/json"]

export function useAddMember(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: AddMemberBody): Promise<ProjectMemberResponse> =>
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
    mutationFn: async ({ userId, role }: { userId: string; role: ChangeRoleBody["role"] }) =>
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

export const memberLookupQuery = (projectId: string | undefined, q: string) =>
  queryOptions({
    queryKey: projectKeys.memberLookup(projectId, q),
    queryFn: async (): Promise<MemberLookupResponse> => lookupMemberResponse(projectId!, q),
    enabled: !!projectId && q.length >= 2,
    staleTime: 30_000,
  })

/**
 * Users an owner's search box can offer to add. The substring-vs-exact behaviour
 * behind `q` is a settings-gated backend concern (`sharing.memberLookup`); this
 * hook just calls the endpoint the schema exposes either way and only fires past
 * two characters, so a single keystroke doesn't round-trip.
 */
export function useMemberLookup(projectId: string | undefined, q: string, opts?: ReadOptions) {
  const query = memberLookupQuery(projectId, q.trim())
  return useQuery({ ...query, ...gated(query, opts) })
}

/**
 * Plain async lookup for the exact-entry path: a caller typing a full username or
 * email and pressing enter, which must resolve even when `sharing.memberLookup` is
 * off and the substring search behind the hook above never fires.
 */
export async function lookupMember(projectId: string, q: string): Promise<UserPublicResponse[]> {
  return (await lookupMemberResponse(projectId, q)).data
}
