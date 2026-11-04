/** Runs a mutation from a form submit and keeps its failure as an inline sentence. */
import { useState } from "react"
import type { UseMutationResult } from "@tanstack/react-query"
import { ApiError } from "@/lib/api/errors"

interface UseSubmitOptions<TVars, TData> {
  /** Replaces the error sentence for an `ApiError`; return undefined to keep its own message. */
  message?: (error: ApiError) => string | undefined
  onSuccess?: (data: TData, vars: TVars) => void
  /** An error shown before any submit, e.g. one handed over in the URL. */
  initialError?: string | null
}

export function useSubmit<TVars, TData>(
  mutation: UseMutationResult<TData, unknown, TVars>,
  opts: UseSubmitOptions<TVars, TData> = {},
) {
  const [error, setError] = useState<string | null>(opts.initialError ?? null)

  const submit = async (vars: TVars) => {
    setError(null)
    let data: TData
    try {
      data = await mutation.mutateAsync(vars)
    } catch (err) {
      if (err instanceof ApiError) setError(opts.message?.(err) ?? err.message)
      else if (err instanceof Error) setError(err.message)
      else setError(String(err))
      return
    }
    opts.onSuccess?.(data, vars)
  }

  return { submit, pending: mutation.isPending, error, clearError: () => setError(null) }
}
