/**
 * The open report's project id, for a node view that needs project-scoped
 * data — `FigureNodeView`'s `figure.json` fetch, so far. `ReportEditor` only
 * learns the id once its own `useReportDoc` fetch resolves, well after the
 * editor (and its node views) already exist, so this rides down through
 * context rather than an extension option baked in once at construction.
 * `ReactNodeViewRenderer`'s portal still sees it, the same way
 * `PlotDataProvider`'s own context (`plot-render.ts`) reaches a plot node
 * view — `PlotNodeView.test.tsx` is the regression that pattern relies on.
 */
import { createContext, useContext } from "react"

export const ReportProjectContext = createContext<string | undefined>(undefined)

export function useReportProjectId(): string | undefined {
  return useContext(ReportProjectContext)
}
