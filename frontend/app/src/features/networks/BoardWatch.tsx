import { useEffect } from "react"
import { useBoard } from "@/lib/api/queries"
import { observe, tabKey } from "@/workspace"
import type { NetworkDescriptor } from "./kind"

/**
 * Feeds the network's board entry ids to the attention store; renders nothing. It stays off
 * the boards barrel so the lazy watcher chunk does not pull in the board view.
 */
export default function NetworkWatch({ desc }: { desc: NetworkDescriptor }) {
  const { data } = useBoard(desc.projectId, "network", desc.path, { throwOnError: false })
  useEffect(() => {
    if (data) {
      observe(
        tabKey(desc),
        "results",
        data.figures.map((f) => f.entry_id),
      )
    }
  }, [data, desc])
  return null
}
