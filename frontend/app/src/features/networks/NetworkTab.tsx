import { useNetworkDetail } from "@/lib/api/queries"
import { KINDS, TabPage, useDescriptor } from "@/workspace"

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function NetworkTab() {
  const desc = useDescriptor("network")
  const { path, projectId } = desc
  // Read only to throw a failed detail to the boundary.
  useNetworkDetail(projectId, path)

  if (!path) return null

  return <TabPage kind={KINDS.network} entity={desc} />
}
