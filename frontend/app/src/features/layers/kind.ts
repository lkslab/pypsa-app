import { createElement, lazy, useMemo } from "react"
import { Layers } from "lucide-react"
import { useBoard } from "@/lib/api/queries"
import type { TabKind } from "@/workspace"
import { MAP_TAB_FIELDS } from "./fields"

export type MapDescriptor = { kind: "map"; projectId: string }

/** One explorer row per project; `count` is the number of layers on its map board. */
type MapRow = { count: number | undefined }

export const MAP_KIND = {
  id: "map",
  segment: "map",
  isDescriptor: (v): v is MapDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "map" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  key: (desc) => desc.projectId,
  encodeId: () => "",
  decodeId: (raw, projectId) => (raw === "" || raw === "/" ? { kind: "map", projectId } : null),
  fields: [],
  sections: [
    {
      id: "layers",
      label: "Layers",
      unseenLabel: "New layers",
      fields: MAP_TAB_FIELDS,
      component: lazy(() => import("./MapTab")),
    },
  ],
  defaultSection: () => "layers",
  content: lazy(() => import("./MapTab")),
  Watch: lazy(() => import("./MapWatch")),
  Icon: Layers,
  useName: () => "Map",
  useOwner: (desc) => ({ projectId: desc.projectId }),
  references: false,
  explorer: {
    label: "Map",
    order: 3,
    useList: (projectId) => {
      const { data } = useBoard(projectId ?? "", "map", projectId ?? "", {
        enabled: !!projectId,
        throwOnError: false,
      })
      const count = data?.figures.length
      // A stable array, so consumers memoising on `items` (the palette) skip a rebuild per render.
      const items = useMemo(() => (projectId ? [{ count }] : undefined), [projectId, count])
      return { items }
    },
    rowOf: (row, projectId) => ({
      desc: { kind: "map", projectId },
      label: "Map",
      icon: createElement(Layers, { className: "size-3.5 shrink-0 text-muted-foreground" }),
      links: [],
      trailing:
        row.count === undefined
          ? undefined
          : createElement(
              "span",
              { "aria-label": `${row.count} layers`, className: "text-2xs text-muted-foreground" },
              row.count,
            ),
    }),
    actions: () => [],
    categoryActions: () => [],
  },
} as const satisfies TabKind<MapDescriptor, MapRow, MapRow>
