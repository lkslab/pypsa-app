import { ErrorState } from "@/components/list-rows"
import { useNetworkDetail } from "@/lib/api/queries"
import { KINDS, TabPage, useDescriptor } from "@/workspace"

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function NetworkTab() {
  const desc = useDescriptor("network")
  const { path, projectId } = desc
  const { error, refetch } = useNetworkDetail(projectId, path)

  if (!path) return null
  if (error) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
      </div>
    )
  }

  return <TabPage kind={KINDS.network} entity={desc} />
}
