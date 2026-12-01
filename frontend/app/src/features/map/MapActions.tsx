/** The pill's map actions for a figure, with Add to map only where the surface has a project map. */
import { isInputPayload } from "@/features/charts"
import type { ChartRenderResponse } from "@/lib/api/types"
import { AddToMap } from "./AddToMap"
import { OpenOnMap } from "./OpenOnMap"

export function MapActions({
  payload,
  title,
  add,
}: {
  payload: ChartRenderResponse | null
  title: string
  /** The project and surface to place the figure on, without it only Open on map shows. */
  add?: { projectId: string; caption: string }
}) {
  if (!payload || !isInputPayload(payload)) return null
  return (
    <>
      <OpenOnMap payload={payload} title={title} />
      {add && (
        <AddToMap projectId={add.projectId} payload={payload} title={title} caption={add.caption} />
      )}
    </>
  )
}
