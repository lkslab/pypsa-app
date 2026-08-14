/**
 * Session and capability state: who is signed in, what the deployment allows,
 * and what this user may write. It lives here rather than under features/
 * because the shell chrome reads it the same way it reads tabs and docks, and
 * chrome must not reach into a feature. LoginPage is the feature; this is not.
 */
import { createContext, useContext, type ReactNode } from "react"
import { useQuery } from "@tanstack/react-query"
import { api, unwrap, type UserResponse, type VersionResponse } from "@/lib/api/client"
import { useVersion } from "@/lib/api/queries"

/**
 * "pending" is signed in but not yet approved: the server refuses everything else.
 * "error" is the session itself being unknowable — /auth/me failed for a reason
 * that is not an answer, so the shell can say so instead of spinning.
 */
export type AuthMode = "loading" | "authenticated" | "anonymous" | "single-user" | "pending" | "error"

interface AuthState {
  mode: AuthMode
  user: UserResponse | null
  version: VersionResponse | null
  demoMode: boolean
  runsEnabled: boolean
  agentEnabled: boolean
  /** May act on other people's networks and runs. True in single-user mode, which owns everything. */
  isAdmin: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister: boolean
  /** Every write is refused server-side, so the UI offers none of them. */
  readOnly: boolean
}

const AuthContext = createContext<AuthState>({
  mode: "loading",
  user: null,
  version: null,
  demoMode: false,
  runsEnabled: false,
  agentEnabled: false,
  isAdmin: false,
  canAdminister: false,
  readOnly: false,
})

/**
 * Names from the backend's Permission enum. The server already computes the
 * signed-in user's set and sends it on UserResponse, so the capability rules
 * are read from there rather than re-derived from the role string here.
 */
const PERM = {
  networksManageAll: "networks:manage_all",
  runsManageAll: "runs:manage_all",
  usersManage: "users:manage",
} as const

/**
 * The capability flags, read from the permission set the server computed rather
 * than re-derived from the role string. Single-user mode has no account to carry
 * permissions and owns everything.
 */
export function capabilities(
  mode: AuthMode,
  user: Pick<UserResponse, "permissions"> | null,
): Pick<AuthState, "isAdmin" | "canAdminister"> {
  const perms = new Set(user?.permissions ?? [])
  return {
    isAdmin:
      mode === "single-user" ||
      (perms.has(PERM.networksManageAll) && perms.has(PERM.runsManageAll)),
    canAdminister: mode === "authenticated" && perms.has(PERM.usersManage),
  }
}

interface MeResult {
  mode: AuthMode
  user: UserResponse | null
}

async function fetchMe(): Promise<MeResult> {
  const res = await api.GET("/api/v1/auth/me")
  if (res.response.status === 400) return { mode: "single-user", user: null } // auth disabled
  if (res.response.status === 401) return { mode: "anonymous", user: null }
  const user = unwrap(res)
  return { mode: user.role === "pending" ? "pending" : "authenticated", user }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const { data: version } = useVersion()
  const { data: me, isError } = useQuery({
    queryKey: ["me"],
    queryFn: fetchMe,
    staleTime: 5 * 60_000,
    retry: false,
  })

  // fetchMe answers 400 and 401; anything else (5xx, offline) is not an answer,
  // and with retry off it would otherwise leave the shell on "loading" forever.
  const mode: AuthMode = isError ? "error" : (me?.mode ?? "loading")
  const user = me?.user ?? null
  const value: AuthState = {
    mode,
    user,
    version: version ?? null,
    demoMode: version?.demo_mode ?? false,
    runsEnabled: version?.runs_enabled ?? false,
    agentEnabled: version?.agent_enabled ?? false,
    ...capabilities(mode, user),
    readOnly: version?.demo_mode ?? false,
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export const useAuth = () => useContext(AuthContext)

/**
 * Whether the signed-in user may write to something owned by `owner`. The server
 * refuses writes on other people's networks and runs, so the UI offers none.
 * In single-user mode there is no user to compare against and nothing is foreign.
 */
export function mayWriteOwned(
  owner: string,
  { readOnly, isAdmin, user }: Pick<AuthState, "readOnly" | "isAdmin" | "user">,
): boolean {
  if (readOnly) return false
  return isAdmin || !user || owner === user.username
}

/** Bound to the current auth state, for row menus and action bars. */
export function useMayWrite(): (owner: string) => boolean {
  const { readOnly, isAdmin, user } = useAuth()
  return (owner) => mayWriteOwned(owner, { readOnly, isAdmin, user })
}

export function logout() {
  window.location.assign("/api/v1/auth/logout")
}
