import { AgentModelsPanel } from "@/features/settings"

/**
 * The instance-wide assistant connection and its curated model table.
 * AgentModelsPanel owns its own containers (a bare form, a `Card` around
 * the table), so this stays a passthrough — AdminPage wraps it in the same
 * padded, card-free shell as the other mixed-content admin tabs.
 */
export function ModelsTab() {
  return <AgentModelsPanel />
}
