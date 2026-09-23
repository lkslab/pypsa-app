import { Card } from "@/components/ui/card"
import { AgentModelsPanel } from "@/features/settings"

/** The instance-wide assistant connection and its curated model table. */
export function ModelsTab() {
  return (
    <Card className="p-6">
      <AgentModelsPanel />
    </Card>
  )
}
