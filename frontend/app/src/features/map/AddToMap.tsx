/** The pill's "Add to map" toggle: places a grid, geometry or capacity-map figure on the project's map board, or takes it off. */
import { Layers } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import type { MapPayload } from "@/features/charts"
import { useAddBoardEntry, useBoard, useProject, useRemoveBoardEntry } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { markUnseen, tabKey, useTabStore, type TabDescriptor } from "@/workspace"

/** JSON with object keys sorted, so two definitions compare by content, not key order. */
function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
      : v,
  )
}

const sameDefinition = (a: unknown, b: unknown): boolean => canonical(a) === canonical(b)

export function AddToMap({
  projectId,
  payload,
  title,
  caption,
}: {
  projectId: string
  payload: MapPayload
  title: string
  /** The surface the figure sits on, written as the entry's origin line. */
  caption: string
}) {
  const { data: project } = useProject(projectId)
  const { data: board } = useBoard(projectId, "map", projectId)
  const add = useAddBoardEntry(projectId, "map", projectId)
  const remove = useRemoveBoardEntry(projectId, "map", projectId)
  const held = board?.figures.find((f) => sameDefinition(f.definition, payload.definition))
  const editable = !!project && canEdit(project.effective_role)

  const toggle = () => {
    if (held) {
      remove.mutate(held.entry_id)
      return
    }
    add.mutate(
      { definition: payload.definition, title, caption },
      {
        onSuccess: () => {
          const desc: TabDescriptor = { kind: "map", projectId }
          const open = useTabStore
            .getState()
            .projects[projectId]?.groups.some((g) => g.entries.some((e) => e.key === tabKey(desc)))
          if (open) return
          useTabStore.getState().openInBackground(desc, { section: "layers" })
          markUnseen(tabKey(desc), "layers")
        },
      },
    )
  }

  return (
    <IconButton
      label="Add to map"
      variant="ghost"
      size="icon-sm"
      shape="pill"
      aria-pressed={!!held}
      disabled={!editable || add.isPending || remove.isPending}
      onClick={toggle}
    >
      <Layers />
    </IconButton>
  )
}
