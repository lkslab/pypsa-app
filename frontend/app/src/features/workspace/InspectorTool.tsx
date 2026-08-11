import { useFocusedNetworkId } from "@/stores/tabs"
import { clearFocusedSelection, useFocusedSelection } from "@/stores/workspace"
import { Inspector } from "./Inspector"

/** The inspector follows the focused network tab's selection, wherever it is docked. */
export default function InspectorTool() {
  const networkId = useFocusedNetworkId()
  const selection = useFocusedSelection()

  if (!networkId) {
    return <div className="p-4 text-[13px] text-muted-foreground">Open a network to use this panel.</div>
  }

  return <Inspector networkId={networkId} selection={selection} onClose={clearFocusedSelection} />
}
