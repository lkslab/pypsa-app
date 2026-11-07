/**
 * The app version, the signed-in user, and the auth flows: login, register,
 * setup, logout and the password change.
 */
import { queryOptions, useMutation, useQuery } from "@tanstack/react-query"
import { api, unwrap, unwrapVoid } from "../client"
import type { LoginRequest, RegisterRequest, SetupRequest, UserResponse } from "../types"
import { showApiError, type ReadOptions } from "./shared"

export const authKeys = {
  version: () => ["auth", "version"],
  me: () => ["auth", "me"],
}

export const versionQuery = () =>
  queryOptions({
    queryKey: authKeys.version(),
    queryFn: async () => unwrap(await api.GET("/api/v1/version/")),
    staleTime: Infinity,
  })

export function useVersion(opts?: ReadOptions) {
  return useQuery({ ...versionQuery(), ...opts })
}

/**
 * The signed-in user, or null when there is none. /auth/me answers 200, 401
 * (signed out) or 403 (the account is no longer active); both refusals mean no
 * session, so this is the one read that looks at a status.
 */
export const meQuery = () =>
  queryOptions({
    queryKey: authKeys.me(),
    queryFn: async ({ signal }): Promise<UserResponse | null> => {
      const res = await api.GET("/api/v1/auth/me", { signal })
      if (res.response.status === 401 || res.response.status === 403) return null
      return unwrap(res)
    },
    staleTime: 5 * 60_000,
    retry: false,
  })

export function useMe(opts?: ReadOptions) {
  return useQuery({ ...meQuery(), ...opts })
}

/** POST the logout (204 either way), then land on the login screen. */
export function useLogout() {
  return useMutation({
    mutationFn: async () => unwrapVoid(await api.POST("/api/v1/auth/logout")),
    onSettled: () => window.location.assign("/login"),
  })
}

/** A signed-in user changing their own password. 403 on a wrong current password. */
export function useChangePassword() {
  return useMutation({
    mutationFn: async (body: { current_password: string; new_password: string }) =>
      unwrapVoid(await api.PUT("/api/v1/auth/password", { body })),
    onError: showApiError,
  })
}

/**
 * The three auth pages (login, register, setup) render their own inline error and
 * redirect themselves on success, so these hooks add no toast and no `onError`,
 * just `mutateAsync` to await and `isPending` to disable the submit button.
 */
export function useLogin() {
  return useMutation({
    mutationFn: async (body: LoginRequest) =>
      unwrap(await api.POST("/api/v1/auth/login", { body })),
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
    mutationFn: async (body: SetupRequest) =>
      unwrap(await api.POST("/api/v1/auth/setup", { body })),
  })
}
