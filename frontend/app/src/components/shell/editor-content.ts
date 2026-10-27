import { lazy, type ComponentType, type LazyExoticComponent } from "react"
import type { TabDescriptor } from "@/stores/tabs"

/**
 * What a workspace tab of each kind renders. Pages own everything else; only
 * the artifacts that benefit from side-by-side editing live here.
 */
export const TAB_CONTENT: Record<TabDescriptor["kind"], LazyExoticComponent<ComponentType>> = {
  network: lazy(() => import("@/features/workspace/WorkspacePage")),
  report: lazy(() => import("@/features/reports/ReportTab")),
  file: lazy(() => import("@/features/projects/FileTab")),
  context: lazy(() => import("@/features/assistant/ContextTab")),
  ranking: lazy(() => import("@/features/assistant/FigureRankingTab")),
  knowledge: lazy(() => import("@/features/assistant/KnowledgeTab")),
  run: lazy(() => import("@/features/runs/RunPage")),
  planned: lazy(() => import("@/features/runs/PlannedRunPage")),
}
