/**
 * Session and capability state: who is signed in, what the deployment allows,
 * and what this user may write. It lives here rather than under features/
 * because the shell chrome reads it the same way it reads tabs and panels, and
 * chrome must not reach into a feature. LoginPage is the feature; this is not.
 */
import { createContext, useContext, type ReactNode } from "react"
import { useQuery } from "@tanstack/react-query"
import { api, unwrap, type UserResponse, type VersionResponse } from "@/lib/api/client"
import { useVersion } from "@/lib/api/queries"

/**
 * "single-user" is auth switched off: no login anywhere, everything owned. A
 * pending account can no longer hold a session, so there is no signed-in pending
 * mode. "error" is the session being unknowable — /auth/me failed for a reason
 * that is not an answer, so the shell can say so instead of spinning.
 */
export type AuthMode = "loading" | "authenticated" | "anonymous" | "single-user" | "error"

interface AuthState {
  mode: AuthMode
  /** Where the app is deployed, a local single-user install or a shared server. */
  deploymentMode: "local" | "server"
  user: UserResponse | null
  version: VersionResponse | null
  demoMode: boolean
  runsEnabled: boolean
  agentEnabled: boolean
  /** Models users may pick for the assistant. The first entry is the default. */
  agentModels: string[]
  /** No admin account exists yet, so every route funnels to the setup screen. */
  setupRequired: boolean
  /** Self-service registration is open, so the login page offers a way to it. */
  registrationEnabled: boolean
  /** May act on other people's networks and runs. True in single-user mode, which owns everything. */
  isAdmin: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister: boolean
  /** Every write is refused server-side, so the UI offers none of them. */
  readOnly: boolean
}

const AuthContext = createContext<AuthState>({
  mode: "loading",
  deploymentMode: "server",
  user: null,
  version: null,
  demoMode: false,
  runsEnabled: false,
  agentEnabled: false,
  agentModels: [],
  setupRequired: false,
  registrationEnabled: false,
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
  mode: "authenticated" | "anonymous"
  user: UserResponse | null
}

// /auth/me now answers 200 or 401 only. It is consulted solely when auth is on;
// with it off the deployment is single-user and there is no session to read.
async function fetchMe(): Promise<MeResult> {
  const res = await api.GET("/api/v1/auth/me")
  if (res.response.status === 401) return { mode: "anonymous", user: null }
  const user = unwrap(res)
  return { mode: "authenticated", user }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const { data: version } = useVersion()
  // version.auth carries whether login exists at all. Only an explicit enabled:false
  // is single-user; an absent block (feature-test stubs) still consults /auth/me.
  const auth = version?.auth
  const authDisabled = auth?.enabled === false
  const setupRequired = auth?.enabled === true && auth.setup_required
  const registrationEnabled = auth?.registration_enabled ?? false

  const { data: me, isError } = useQuery({
    queryKey: ["me"],
    queryFn: fetchMe,
    staleTime: 5 * 60_000,
    retry: false,
    // No session exists with auth off, or before the first admin is created.
    enabled: !authDisabled && !setupRequired,
  })

  let mode: AuthMode
  if (!version) mode = "loading"
  else if (authDisabled) mode = "single-user"
  else if (setupRequired) mode = "anonymous" // routing funnels this to /setup
  else if (isError) mode = "error"
  else mode = me?.mode ?? "loading"

  const user = me?.user ?? null
  const value: AuthState = {
    mode,
    deploymentMode: version?.mode ?? "server",
    user,
    version: version ?? null,
    demoMode: version?.demo_mode ?? false,
    runsEnabled: version?.runs_enabled ?? false,
    agentEnabled: version?.agent_enabled ?? false,
    agentModels: version?.agent_models ?? [],
    setupRequired,
    registrationEnabled,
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

/**
 * Whether the signed-in user owns something. Narrower than mayWrite, for the
 * writes the server keeps to the owner even against an admin. Filing an object
 * under a project is one, and an admin's click there only ever comes back 404.
 */
export function useIsOwner(): (owner: string) => boolean {
  const { readOnly, user } = useAuth()
  return (owner) => !readOnly && (!user || owner === user.username)
}

/** POST the logout (204 either way), then land on the login screen. */
export function logout() {
  void api.POST("/api/v1/auth/logout").finally(() => window.location.assign("/login"))
}
