/**
 * Admin surfaces: runs mirror of the owner lists, backends, and user
 * management (roles, approval, resets).
 */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { humanize } from "@/lib/format"
import { api, unwrap, unwrapVoid } from "../client"
import type {
  AdminProjectListResponse,
  AdminUsageResponse,
  AgentSessionListResponse,
  BackendResponse,
  RunListResponse,
  UserCreate,
  UserListParams,
  UserListResponse,
  UserRole,
  WalletResponse,
  WalletUpdate,
} from "../types"
import type { paths } from "../schema"
import { showApiError, type ReadOptions } from "./shared"
import type { ProjectListParams } from "./projects"
import type { RunListParams } from "./runs"

export const adminKeys = {
  runs: () => ["admin", "runs"],
  runList: (params: RunListParams) => ["admin", "runs", params],
  users: () => ["admin", "users"],
  wallet: (userId: string) => ["admin", "wallet", userId],
  userList: (params: UserListParams) => ["admin", "users", params],
  backends: () => ["admin", "backends"],
  sessions: () => ["admin", "sessions"],
  sessionList: (params: AdminSessionListParams) => ["admin", "sessions", params],
  projectList: (params: ProjectListParams) => ["admin", "projects", params],
  usage: (month: string | null) => ["admin", "usage", month],
}

/**
 * The admin lists take the same params as the owner-facing ones and return the
 * same shapes, so the admin tabs pass these factories to ListPage.
 */
export const adminRunsQuery = (params: RunListParams) =>
  queryOptions({
    queryKey: adminKeys.runList(params),
    queryFn: async ({ signal }): Promise<RunListResponse> =>
      unwrap(
        await api.GET("/api/v1/admin/runs", {
          signal,
          params: { query: params },
        }),
      ),
  })

/** Every user, name-sorted: what pickers and the allowlist dialog read. */
export const USER_LOOKUP: UserListParams = {
  limit: 200,
  sort_by: "username",
  sort_dir: "asc",
}

export const adminUsersQuery = (params: UserListParams = USER_LOOKUP) =>
  queryOptions({
    queryKey: adminKeys.userList(params),
    queryFn: async ({ signal }): Promise<UserListResponse> =>
      unwrap(
        await api.GET("/api/v1/admin/users", {
          signal,
          params: { query: params },
        }),
      ),
  })

export function useAdminUsers(params: UserListParams = USER_LOOKUP, opts?: ReadOptions) {
  return useQuery({ ...adminUsersQuery(params), ...opts })
}

export const adminBackendsQuery = () =>
  queryOptions({
    queryKey: adminKeys.backends(),
    queryFn: async ({ signal }) => unwrap(await api.GET("/api/v1/admin/backends", { signal })),
  })

export function useAdminBackends(opts?: ReadOptions) {
  return useQuery({ ...adminBackendsQuery(), ...opts })
}

/** Every project (admin only), regardless of membership. Same params as the owner-facing list. */
export const adminProjectsQuery = (params: ProjectListParams) =>
  queryOptions({
    queryKey: adminKeys.projectList(params),
    queryFn: async ({ signal }): Promise<AdminProjectListResponse> =>
      unwrap(
        await api.GET("/api/v1/admin/projects", {
          signal,
          params: { query: params },
        }),
      ),
  })

/** Every user's spend for one calendar month (`YYYY-MM`, UTC); null reads the current month. */
export const adminUsageQuery = (month: string | null) =>
  queryOptions({
    queryKey: adminKeys.usage(month),
    queryFn: async ({ signal }): Promise<AdminUsageResponse> =>
      unwrap(
        await api.GET("/api/v1/admin/usage", {
          signal,
          params: { query: { month } },
        }),
      ),
  })

export function useAdminUsage(month: string | null, opts?: ReadOptions) {
  return useQuery({ ...adminUsageQuery(month), ...opts })
}

/** Replace a backend's whole allowlist atomically. */
export function useSetBackendAllowlist() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({
      backendId,
      userIds,
    }: {
      backendId: string
      userIds: string[]
    }): Promise<BackendResponse> =>
      unwrap(
        await api.PUT("/api/v1/admin/backends/{backend_id}/allowlist", {
          params: { path: { backend_id: backendId } },
          body: { user_ids: userIds },
        }),
      ),
    onSuccess: () => {
      toast.success("Allowlist updated")
      qc.invalidateQueries({ queryKey: adminKeys.backends() })
    },
    onError: showApiError,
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

/** `UserResponse.status` comes over the wire as a plain string with no enum in the schema, so this list is the one place the three lifecycle values are spelled out. */
export const USER_STATUSES = ["pending", "active", "disabled"] as const
export type UserStatus = (typeof USER_STATUSES)[number]

const invalidateUsers = (qc: ReturnType<typeof useQueryClient>) =>
  qc.invalidateQueries({ queryKey: adminKeys.users() })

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
      unwrap(
        await api.POST("/api/v1/admin/users/{user_id}/approve", {
          params: { path: { user_id: userId } },
        }),
      ),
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
      unwrap(
        await api.DELETE("/api/v1/admin/users/{user_id}", {
          params: { path: { user_id: userId } },
        }),
      ),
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

/** Disable blocks a user's login and revokes their sessions, doubles as reject for a pending signup, and 409s if it would remove the last admin. */
export function useDisableUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: string) =>
      unwrapVoid(
        await api.POST("/api/v1/admin/users/{user_id}/disable", {
          params: { path: { user_id: userId } },
        }),
      ),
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
      unwrapVoid(
        await api.POST("/api/v1/admin/users/{user_id}/enable", {
          params: { path: { user_id: userId } },
        }),
      ),
    onSuccess: () => {
      toast.success("User enabled")
      invalidateUsers(qc)
    },
    onError: showApiError,
  })
}

// ---------- Admin sessions ----------

export type AdminSessionListParams = NonNullable<
  paths["/api/v1/admin/sessions"]["get"]["parameters"]["query"]
>

/** Every assistant session across every user and project. Identity and placement only, the admin listing never carries messages. */
export const adminSessionsQuery = (params: AdminSessionListParams) =>
  queryOptions({
    queryKey: adminKeys.sessionList(params),
    queryFn: async ({ signal }): Promise<AgentSessionListResponse> =>
      unwrap(
        await api.GET("/api/v1/admin/sessions", {
          signal,
          params: { query: params },
        }),
      ),
  })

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
      qc.invalidateQueries({ queryKey: adminKeys.sessions() })
    },
    onError: showApiError,
  })
}

export const adminWalletQuery = (userId: string) =>
  queryOptions({
    queryKey: adminKeys.wallet(userId),
    queryFn: async ({ signal }): Promise<WalletResponse> =>
      unwrap(
        await api.GET("/api/v1/admin/users/{user_id}/wallet", {
          signal,
          params: { path: { user_id: userId } },
        }),
      ),
  })

export function useAdminWallet(userId: string) {
  return useQuery(adminWalletQuery(userId))
}

export function useUpdateWallet(userId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: WalletUpdate) =>
      unwrap(
        await api.PATCH("/api/v1/admin/users/{user_id}/wallet", {
          params: { path: { user_id: userId } },
          body,
        }),
      ),
    onSuccess: (wallet) => {
      toast.success("Wallet updated")
      qc.setQueryData(adminKeys.wallet(userId), wallet)
    },
    onError: showApiError,
  })
}

/** `amount` is in micro-units of the billing currency. */
export function useGrantCredit(userId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: { amount: number; note: string | null }) =>
      unwrap(
        await api.POST("/api/v1/admin/users/{user_id}/wallet/grants", {
          params: { path: { user_id: userId } },
          body,
        }),
      ),
    onSuccess: (wallet) => {
      toast.success("Credit granted")
      qc.setQueryData(adminKeys.wallet(userId), wallet)
    },
    onError: showApiError,
  })
}
