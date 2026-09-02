/**
 * The browser tab title. The shell publishes a baseline for the section and the
 * page on screen overrides it, so every route says where it is even before its
 * artifact has a name.
 *
 * Claims are resolved by precedence, not by who wrote last: effects run
 * child-before-parent, so a page cannot win a race against the shell above it.
 * Level first, then mount order, so two claims of the same level (the workspace
 * and a tab whose content does not resolve) settle the same way however often
 * either re-renders. A claim with no title defers to the one below, which is how
 * a detail page waits out its query without blanking the section.
 */
import { useEffect, useId, useRef } from "react"

const APP_NAME = "PyPSA App"

const BASELINE = 0
const PAGE = 1

interface Claim {
  title: string | undefined
  level: number
  /** Mount order, the tie-breaker within a level. */
  seq: number
}

/** Live claims by hook instance. */
const claims = new Map<string, Claim>()
let nextSeq = 0

function apply(): void {
  let best: Claim | undefined
  for (const claim of claims.values()) {
    if (!claim.title) continue
    if (!best || claim.level > best.level || (claim.level === best.level && claim.seq > best.seq)) {
      best = claim
    }
  }
  document.title = best?.title ? `${best.title} · ${APP_NAME}` : APP_NAME
}

function useTitleClaim(title: string | undefined, level: number): void {
  const id = useId()
  // Taken once per hook instance, so re-registering on a title change cannot
  // move a claim ahead of one that mounted after it.
  const ref = useRef<number>(null)
  ref.current ??= nextSeq++
  const seq = ref.current

  useEffect(() => {
    claims.set(id, { title, level, seq })
    apply()
    return () => {
      claims.delete(id)
      apply()
    }
  }, [id, title, level, seq])
}

/** Set document.title to "<title> · PyPSA App", or the bare app name without one. */
export function useDocumentTitle(title: string | undefined): void {
  useTitleClaim(title, PAGE)
}

/** The same, but yielding to any page that names itself. For the app shell. */
export function useBaselineTitle(title: string | undefined): void {
  useTitleClaim(title, BASELINE)
}
