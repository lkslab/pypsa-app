import type { ScopeKind } from "@/lib/api/types"
import type { TabDescriptor } from "@/workspace"

/** The tab showing a scope's board and its section, the one place a new scope kind adds a branch. */
export function scopeTab(
  kind: ScopeKind,
  projectId: string,
  scopeId: string,
): { desc: TabDescriptor; section: string } {
  switch (kind) {
    case "network":
      return { desc: { kind: "network", projectId, path: scopeId }, section: "results" }
    case "run":
      return { desc: { kind: "run", projectId, runId: scopeId }, section: "inputs" }
    case "map":
      return { desc: { kind: "map", projectId }, section: "layers" }
    case "compare":
      return { desc: { kind: "run", projectId, runId: scopeId }, section: "compare" }
  }
}
