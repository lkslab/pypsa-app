/**
 * The browser tab title. The shell publishes a baseline for the section and the
 * page on screen overrides it, so every route says where it is even before its
 * artifact has a name.
 *
 * Claims are resolved by precedence, not by who wrote last: effects run
 * child-before-parent, so a page cannot win a race against the shell above it.
 * A claim with no title defers to the one below, which is how a detail page
 * waits out its query without blanking the section.
 */
import { useEffect, useId } from "react"

const APP_NAME = "PyPSA App"

const BASELINE = 0
const PAGE = 1

/** Live claims by hook instance, most specific level wins. */
const claims = new Map<string, { title: string | undefined; level: number }>()

function apply(): void {
  let best: number | undefined
  let title: string | undefined
  for (const claim of claims.values()) {
    if (claim.title && (best === undefined || claim.level >= best)) {
      best = claim.level
      title = claim.title
    }
  }
  document.title = title ? `${title} · ${APP_NAME}` : APP_NAME
}

function useTitleClaim(title: string | undefined, level: number): void {
  const id = useId()
  useEffect(() => {
    claims.set(id, { title, level })
    apply()
    return () => {
      claims.delete(id)
      apply()
    }
  }, [id, title, level])
}

/** Set document.title to "<title> · PyPSA App", or the bare app name without one. */
export function useDocumentTitle(title: string | undefined): void {
  useTitleClaim(title, PAGE)
}

/** The same, but yielding to any page that names itself. For the app shell. */
export function useBaselineTitle(title: string | undefined): void {
  useTitleClaim(title, BASELINE)
}
