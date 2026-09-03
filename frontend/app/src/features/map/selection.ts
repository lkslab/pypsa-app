/**
 * A network tab's location selection. Pure set arithmetic, no React, so the
 * click, shift-click and lasso rules are the same whichever caller drives them.
 */

export type MapMode = "pan" | "lasso"

export type Selection = ReadonlySet<string>

export const EMPTY: Selection = new Set()

/** A plain click replaces the selection; a shift-click toggles one location. */
export function click(sel: Selection, loc: string, shift: boolean): Selection {
  if (!shift) return new Set([loc])
  const next = new Set(sel)
  if (next.has(loc)) next.delete(loc)
  else next.add(loc)
  return next
}

/** A lasso adds its catch to the selection; a shift-lasso removes it instead. */
export function lasso(sel: Selection, locs: Iterable<string>, shift: boolean): Selection {
  const next = new Set(sel)
  for (const loc of locs) {
    if (shift) next.delete(loc)
    else next.add(loc)
  }
  return next
}

export function clear(): Selection {
  return EMPTY
}
