import type { ComponentType } from "react"
import type { LucideIcon } from "lucide-react"

export const DOCK_IDS = ["left", "bottom", "right"] as const
export type DockId = (typeof DOCK_IDS)[number]

export const DOCK_LABELS: Record<DockId, string> = {
  left: "Primary side bar",
  bottom: "Panel",
  right: "Secondary side bar",
}

export const TOOL_IDS = ["outline", "networks", "reports", "runs", "tasks", "inspector", "assistant"] as const
export type ToolId = (typeof TOOL_IDS)[number]

/**
 * Where a tool lands when it has no stored position. Kept here rather than in the
 * registry so the dock store can normalise persisted state without pulling in every
 * tool's component.
 */
export const TOOL_DEFAULT_DOCK: Record<ToolId, DockId> = {
  outline: "left",
  networks: "left",
  reports: "left",
  runs: "bottom",
  tasks: "bottom",
  inspector: "right",
  assistant: "right",
}

/** Session-level availability inputs — the same for every tool. */
export interface ToolCtx {
  runsEnabled: boolean
  assistantEnabled: boolean
}

export interface ToolBadge {
  count?: number
  alert?: boolean
}

export interface ToolDefinition {
  id: ToolId
  title: string
  icon: LucideIcon
  /**
   * Tools take no props: a tool that reads its own context can be rendered by any
   * dock without the shell knowing what it needs.
   */
  component: ComponentType
  /** Rendered in the dock header while this tool is the active one. */
  actions?: ComponentType
  /** Availability gate — a disabled tool keeps its dock slot but never renders. */
  enabled?: (ctx: ToolCtx) => boolean
  /** Live badge. Called from a per-tool component, so the hook order stays fixed. */
  useBadge?: () => ToolBadge | undefined
}
