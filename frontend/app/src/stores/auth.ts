/**
 * Session and capability state: who is signed in, what the deployment allows,
 * and what this user may write. It lives here rather than under features/
 * because the shell chrome reads it the same way it reads tabs and panels, and
 * chrome must not reach into a feature. LoginPage is the feature; this is not.
 */
import { createContext, useContext } from "react"
import { api, unwrap, type UserResponse, type VersionResponse } from "@/lib/api/client"

/**
 * "single-user" is auth switched off: no login anywhere, everything owned. A
 * pending account can no longer hold a session, so there is no signed-in pending
 * mode. "error" is the session being unknowable — /auth/me failed for a reason
 * that is not an answer, so the shell can say so instead of spinning.
 */
export type AuthMode = "loading" | "authenticated" | "anonymous" | "single-user" | "error"

/** The assistant surface, missing from the instance, present but lacking an LLM config, or usable. */
export type AgentState = "unavailable" | "unconfigured" | "ready"

export interface AuthState {
  mode: AuthMode
  /** Where the app is deployed, a local single-user install or a shared server. */
  deploymentMode: "local" | "server"
  user: UserResponse | null
  version: VersionResponse | null
  runsEnabled: boolean
  agent: AgentState
  /** Models users may pick for the assistant. The first entry is the default. */
  agentModels: string[]
  /** No admin account exists yet, so every route funnels to the setup screen. */
  setupRequired: boolean
  /** Self-service registration is open, so the login page offers a way to it. */
  registrationEnabled: boolean
  /** Password sign-in is offered. False on an SSO-only deployment. */
  passwordLoginEnabled: boolean
  /** SSO sign-in is offered. */
  oidcEnabled: boolean
  /** Login button label for SSO, e.g. "Sign in with Okta". Null when OIDC is off. */
  oidcProviderName: string | null
  /** May act on other people's networks and runs. True in single-user mode, which owns everything. */
  isAdmin: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister: boolean
}

export const AuthContext = createContext<AuthState>({
  mode: "loading",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: false,
  agent: "unavailable",
  agentModels: [],
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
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

export interface MeResult {
  mode: "authenticated" | "anonymous"
  user: UserResponse | null
}

// /auth/me now answers 200 or 401 only. It is consulted solely when auth is on;
// with it off the deployment is single-user and there is no session to read.
export async function fetchMe(): Promise<MeResult> {
  const res = await api.GET("/api/v1/auth/me")
  if (res.response.status === 401) return { mode: "anonymous", user: null }
  const user = unwrap(res)
  return { mode: "authenticated", user }
}

export const useAuth = () => useContext(AuthContext)

/**
 * Whether the signed-in user may write to something owned by `owner`. The server
 * refuses writes on other people's networks and runs, so the UI offers none.
 * In single-user mode there is no user to compare against and nothing is foreign.
 */
export function mayWriteOwned(
  owner: string,
  { isAdmin, user }: Pick<AuthState, "isAdmin" | "user">,
): boolean {
  return isAdmin || !user || owner === user.username
}

/** Bound to the current auth state, for row menus and action bars. */
export function useMayWrite(): (owner: string) => boolean {
  const { isAdmin, user } = useAuth()
  return (owner) => mayWriteOwned(owner, { isAdmin, user })
}

/**
 * Whether the signed-in user owns something. Narrower than mayWrite, for the
 * writes the server keeps to the owner even against an admin. Filing an object
 * under a project is one, and an admin's click there only ever comes back 404.
 */
export function useIsOwner(): (owner: string) => boolean {
  const { user } = useAuth()
  return (owner) => !user || owner === user.username
}

/** POST the logout (204 either way), then land on the login screen. */
export function logout() {
  void api.POST("/api/v1/auth/logout").finally(() => window.location.assign("/login"))
}
