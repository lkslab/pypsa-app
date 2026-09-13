/**
 * Admin surfaces: networks/runs mirrors of the owner lists, backends, and user
 * management (roles, approval, resets), plus a signed-in user's own password
 * change.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { humanize } from "@/lib/format"
import {
  api,
  unwrap,
  unwrapVoid,
  type AgentSessionListResponse,
  type NetworkListResponse,
  type RunListResponse,
  type UserCreate,
  type UserRole,
} from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"
import type { NetworkListParams } from "./networks"
import type { RunListParams } from "./runs"

/**
 * The admin lists take the same params as the owner-facing ones and return the
 * same shapes, so the admin surface reuses useListState and ListTable rather
 * than re-implementing search, sort and paging.
 */
export function useAdminNetworks(params: NetworkListParams) {
  return useQuery<NetworkListResponse>({
    queryKey: keys.adminNetworksList(params),
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/networks", { params: { query: params } })),
    placeholderData: keepPreviousData,
  })
}

export function useAdminRuns(params: RunListParams) {
  return useQuery<RunListResponse>({
    queryKey: keys.adminRunsList(params),
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/runs", { params: { query: params } })),
    placeholderData: keepPreviousData,
  })
}

export function useAdminUsers() {
  return useQuery({
    queryKey: keys.adminUsers(),
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/users", { params: { query: { limit: 200 } } })),
  })
}

export function useAdminBackends() {
  return useQuery({
    queryKey: keys.adminBackends(),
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
    queryKey: keys.adminUserStats(userId),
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
 * schema grows a role this list forgets. Account lifecycle (pending, active,
 * disabled) is a separate `status` field, not one of these.
 */
export const USER_ROLES = ["admin", "member"] as const satisfies readonly UserRole[]
type _EveryRoleListed = Exclude<UserRole, (typeof USER_ROLES)[number]> extends never ? true : never
const _everyRoleListed: _EveryRoleListed = true
void _everyRoleListed

/**
 * Account lifecycle states, in the order the admin UI reasons about them.
 * `UserResponse.status` comes over the wire as a plain string (the schema has
 * no enum to tie this to), so this list is the one place the three values are
 * spelled out.
 */
export const USER_STATUSES = ["pending", "active", "disabled"] as const
export type UserStatus = (typeof USER_STATUSES)[number]

const invalidateUsers = (qc: ReturnType<typeof useQueryClient>) =>
  qc.invalidateQueries({ queryKey: keys.adminUsers() })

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
      toast.success(`Role set to ${humanize(role)}`)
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
 * Disable blocks a user's login and revokes their sessions. It doubles as
 * "reject" for a pending signup, and comes back 409 when it would remove the
 * last admin.
 */
export function useDisableUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: string) =>
      unwrapVoid(await api.POST("/api/v1/admin/users/{user_id}/disable", { params: { path: { user_id: userId } } })),
    onSuccess: () => {
      toast.success("Access revoked")
      invalidateUsers(qc)
    },
    onError: showApiError,
  })
}

/** Returns a disabled user to active. */
export function useEnableUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: string) =>
      unwrapVoid(await api.POST("/api/v1/admin/users/{user_id}/enable", { params: { path: { user_id: userId } } })),
    onSuccess: () => {
      toast.success("User enabled")
      invalidateUsers(qc)
    },
    onError: showApiError,
  })
}

// ---------- Admin sessions ----------

export interface AdminSessionListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
}

/**
 * Every assistant session across every user and project — identity and
 * placement only, the admin listing never carries messages.
 */
export function useAdminSessions(params: AdminSessionListParams) {
  return useQuery<AgentSessionListResponse>({
    queryKey: keys.adminSessionsList(params),
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/sessions", { params: { query: params } })),
    placeholderData: keepPreviousData,
  })
}

export function useAdminDeleteSession() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (sessionId: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/admin/sessions/{session_id}", {
          params: { path: { session_id: sessionId } },
        }),
      ),
    onSuccess: () => {
      toast.success("Session deleted")
      qc.invalidateQueries({ queryKey: keys.adminSessions() })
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
