/**
 * The network tab's Results section (lkslab/pypsa-app#495): the network's
 * board, its figures drawn from the results catalogue.
 */
import { useMemo } from "react"
import { useProjectNetwork } from "@/lib/api/queries"
import { networkFileName } from "@/lib/network-path"
import { BoardView } from "@/features/boards"

export default function ResultsView({ projectId, path }: { projectId: string; path: string }) {
  const network = useProjectNetwork(projectId, path)
  const scope = useMemo(() => ({ kind: "network" as const, id: path }), [path])
  return (
    <BoardView
      projectId={projectId}
      scope={scope}
      name={network?.name || networkFileName(path)}
      subject="this network"
      emptyTitle="No results to show"
    />
  )
}
