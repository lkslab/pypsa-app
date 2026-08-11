import { QueryClient } from "@tanstack/react-query"

/**
 * The app's one query client. Exported from its own module so imperative code
 * outside the React tree — command palette actions — can seed and invalidate the
 * same cache the hooks read.
 */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false },
  },
})
