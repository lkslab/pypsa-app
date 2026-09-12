/**
 * Dedup state for a figure's render-failure reports (a tooltip probe that
 * threw, a bindFigure throw), module-level so a remount (a tab switch, a
 * scroll virtualiser) doesn't re-post a failure the session's event history
 * already carries. Kept in its own module, not FigureCard.tsx, so exporting
 * a test-only reset doesn't trip the fast-refresh "only export components"
 * lint rule, which flags any non-component export from a component file.
 */
const reportedFailures = new Set<string>()

/** True when `${figure_id}:${error}` was already reported this page load. */
export function wasFailureReported(key: string): boolean {
  return reportedFailures.has(key)
}

/** Marks `${figure_id}:${error}` as reported. */
export function markFailureReported(key: string): void {
  reportedFailures.add(key)
}

/** Test-only: clears the dedup state so tests don't have to keep inventing
 * unique figure ids to dodge each other's leftover state. */
export function resetReportedFailuresForTest(): void {
  reportedFailures.clear()
}
