import { useEffect, useEffectEvent, type ReactNode } from "react"
import { QueryErrorResetBoundary } from "@tanstack/react-query"
import { ErrorBoundary, ErrorDisclosure } from "@/components/ErrorBoundary"
import { NotFound } from "@/components/NotFound"
import { ErrorState } from "@/components/list-rows"
import { ApiError, isNotFound } from "@/lib/api/errors"

function NotFoundFallback({
  error,
  notFound,
  onNotFound,
}: {
  error: ApiError
  notFound?: ReactNode
  onNotFound?: (error: ApiError) => void
}) {
  // Once per caught error; the callback usually closes or removes the owner.
  const reportNotFound = useEffectEvent((caught: ApiError) => onNotFound?.(caught))
  useEffect(() => {
    reportNotFound(error)
  }, [error])
  return <>{notFound === undefined ? <NotFound /> : notFound}</>
}

/**
 * Where a failed read lands. A 404 renders `notFound` (default `NotFound`) and
 * reports it through `onNotFound`; any other API error renders its message with
 * a retry that refetches the failed queries; a crash in render keeps the plain
 * disclosure. Boundaries nest, and the nearest one to the read wins.
 */
export function QueryBoundary({
  children,
  resetKey,
  notFound,
  onNotFound,
  className,
  frame,
}: {
  children: ReactNode
  resetKey?: unknown
  notFound?: ReactNode
  onNotFound?: (error: ApiError) => void
  className?: string
  /** Wraps whichever fallback renders, for a caller whose children are not inline (a dialog). */
  frame?: (fallback: ReactNode) => ReactNode
}) {
  const framed = (node: ReactNode) => (frame ? frame(node) : node)
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <ErrorBoundary
          resetKey={resetKey}
          fallback={(error, resetBoundary) => {
            if (isNotFound(error)) {
              return framed(
                <NotFoundFallback
                  error={error as ApiError}
                  notFound={notFound}
                  onNotFound={onNotFound}
                />,
              )
            }
            if (error instanceof ApiError) {
              return framed(
                <ErrorState
                  error={error}
                  className={className}
                  onRetry={() => {
                    reset()
                    resetBoundary()
                  }}
                />,
              )
            }
            return framed(
              <ErrorDisclosure
                error={error}
                reset={() => {
                  reset()
                  resetBoundary()
                }}
              />,
            )
          }}
        >
          {children}
        </ErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  )
}
