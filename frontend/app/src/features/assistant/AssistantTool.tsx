import { useFocusedNetworkId } from "@/stores/tabs"
import { AssistantPanel } from "./AssistantPanel"

/** The assistant answers about the active network, so it needs one open. */
export default function AssistantTool() {
  const networkId = useFocusedNetworkId()

  if (!networkId) {
    return <div className="p-4 text-[13px] text-muted-foreground">Open a network to use this panel.</div>
  }
  return <AssistantPanel networkId={networkId} />
}
