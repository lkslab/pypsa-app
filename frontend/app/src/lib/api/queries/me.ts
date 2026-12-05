/** The signed-in user's own wallet and usage, in micro-units of the instance currency. */
import { queryOptions, useQuery } from "@tanstack/react-query"
import { api, unwrap } from "../client"
import type { MeUsageResponse, MeWalletResponse } from "../types"
import type { ReadOptions } from "./shared"

export const meKeys = {
  wallet: () => ["me", "wallet"],
  usage: (month: string | null) => ["me", "usage", month],
}

export const meWalletQuery = () =>
  queryOptions({
    queryKey: meKeys.wallet(),
    queryFn: async ({ signal }): Promise<MeWalletResponse> =>
      unwrap(await api.GET("/api/v1/me/wallet", { signal })),
  })

export function useMeWallet(opts?: ReadOptions) {
  return useQuery({ ...meWalletQuery(), ...opts })
}

/** One calendar month (`YYYY-MM`, UTC); null reads the current month. */
export const meUsageQuery = (month: string | null) =>
  queryOptions({
    queryKey: meKeys.usage(month),
    queryFn: async ({ signal }): Promise<MeUsageResponse> =>
      unwrap(
        await api.GET("/api/v1/me/usage", {
          signal,
          params: { query: { month } },
        }),
      ),
  })

export function useMeUsage(month: string | null, opts?: ReadOptions) {
  return useQuery({ ...meUsageQuery(month), ...opts })
}
