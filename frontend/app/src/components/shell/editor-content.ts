import { lazy, type ComponentType, type LazyExoticComponent } from "react"
import type { TabDescriptor } from "@/stores/tabs"

/**
 * What a workspace tab of each kind renders. Pages own everything else; only
 * the artifacts that benefit from side-by-side editing live here.
 */
export const TAB_CONTENT: Record<TabDescriptor["kind"], LazyExoticComponent<ComponentType>> = {
  network: lazy(() => import("@/features/workspace/WorkspacePage")),
  report: lazy(() => import("@/features/reports/ReportTab")),
  changes: lazy(() => import("@/features/changes/ChangesTab")),
  run: lazy(() => import("@/features/runs/RunTab")),
  figures: lazy(() => import("@/features/assistant/FiguresTab")),
  file: lazy(() => import("@/features/projects/FileTab")),
  context: lazy(() => import("@/features/assistant/ContextTab")),
  knowledge: lazy(() => import("@/features/assistant/KnowledgeTab")),
}
