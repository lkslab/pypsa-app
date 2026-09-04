/**
 * The app version and the three unauthenticated auth flows: login, register,
 * setup.
 */
import { useMutation, useQuery } from "@tanstack/react-query"
import { api, unwrap, type LoginRequest, type RegisterRequest, type SetupRequest } from "../client"
import { keys } from "./keys"

export function useVersion() {
  return useQuery({
    queryKey: keys.version(),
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
