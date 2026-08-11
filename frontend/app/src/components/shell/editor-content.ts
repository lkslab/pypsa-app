import { lazy, type ComponentType, type LazyExoticComponent } from "react"
import type { TabDescriptor } from "@/stores/tabs"

/**
 * What a tab of each kind renders. The router used to own this mapping; with
 * editor groups the content mounts per group, so it lives here — same lazy
 * chunks, no routes.
 */
export const TAB_CONTENT: Record<TabDescriptor["kind"], LazyExoticComponent<ComponentType>> = {
  networks: lazy(() => import("@/features/networks/NetworksListPage")),
  runs: lazy(() => import("@/features/runs/RunsListPage")),
  reports: lazy(() => import("@/features/reports/ReportsListPage")),
  network: lazy(() => import("@/features/workspace/WorkspacePage")),
  run: lazy(() => import("@/features/runs/RunDetailPage")),
  report: lazy(() => import("@/features/reports/ReportPage")),
  settings: lazy(() => import("@/features/settings/SettingsPage")),
  admin: lazy(() => import("@/features/admin/AdminPage")),
}
