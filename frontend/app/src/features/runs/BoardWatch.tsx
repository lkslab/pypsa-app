import { useEffect } from "react"
import { useBoard } from "@/lib/api/queries"
import { observe, tabKey } from "@/workspace"
import type { RunDescriptor } from "./kind"

/**
 * Feeds the run's board entry ids to the attention store; renders nothing. It stays off the
 * boards barrel so the lazy watcher chunk does not pull in the board view.
 */
export default function RunWatch({ desc }: { desc: RunDescriptor }) {
  const { data } = useBoard(desc.projectId, "run", desc.runId, { throwOnError: false })
  useEffect(() => {
    if (data) {
      observe(
        tabKey(desc),
        "inputs",
        data.figures.map((f) => f.entry_id),
      )
    }
  }, [data, desc])
  return null
}
