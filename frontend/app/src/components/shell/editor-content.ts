import { lazy, type ComponentType, type LazyExoticComponent } from "react"
import type { TabDescriptor } from "@/stores/tabs"

/**
 * What a workspace tab of each kind renders. Pages own everything else; only
 * the artifacts that benefit from side-by-side editing live here. A kind with
 * no entry falls through to EditorGroup's not-found state — the run kind is
 * addressable (tabs.ts) before its panel exists.
 */
export const TAB_CONTENT: Partial<Record<TabDescriptor["kind"], LazyExoticComponent<ComponentType>>> = {
  network: lazy(() => import("@/features/workspace/WorkspacePage")),
  report: lazy(() => import("@/features/reports/ReportTab")),
  changes: lazy(() => import("@/features/changes/ChangesTab")),
}
