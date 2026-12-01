import { useEffect } from "react"
import { useBoard } from "@/lib/api/queries"
import { observe, tabKey } from "@/workspace"
import type { MapDescriptor } from "./kind"

/** Feeds the map board's entry ids to the attention store, rendering nothing. */
export default function MapWatch({ desc }: { desc: MapDescriptor }) {
  const { data } = useBoard(desc.projectId, "map", desc.projectId, { throwOnError: false })
  useEffect(() => {
    if (data) {
      observe(
        tabKey(desc),
        "layers",
        data.figures.map((f) => f.entry_id),
      )
    }
  }, [data, desc])
  return null
}
