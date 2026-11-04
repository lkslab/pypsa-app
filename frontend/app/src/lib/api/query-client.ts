import { QueryClient, type QueryClientConfig } from "@tanstack/react-query"
import { ApiError } from "./errors"

/**
 * Reads throw to the nearest boundary unless the query already holds data, so
 * a failed background refetch keeps the stale view. A 4xx is the server's
 * answer and never retries; anything else retries once.
 */
export const queryClientOptions: QueryClientConfig = {
  defaultOptions: {
    queries: {
      throwOnError: (_error, query) => query.state.data === undefined,
      retry: (count, error) => count < 1 && !(error instanceof ApiError && error.status < 500),
      refetchOnWindowFocus: false,
    },
  },
}

/**
 * The app's one query client, imported by `App.tsx` alone. Imperative creators,
 * command palette actions among them, take the `qc` they are given rather than
 * importing this one.
 */
export const queryClient = new QueryClient(queryClientOptions)
