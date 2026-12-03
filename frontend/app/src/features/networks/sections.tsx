/** The network tab's Results, Map and Tables sections, each lazy loading its view so neither chunk loads until it is active. */
import { lazy } from "react"
import { AddToReportMenu, requestChatMessage } from "@/features/assistant"
import { BoardView } from "@/features/boards"
import { AdjustPrompt } from "@/features/charts"
import { MapActions } from "@/features/map"
import { withCaption } from "@/lib/directive"
import type { NetworkDescriptor } from "./kind"

const MapView = lazy(() => import("@/features/networks/map/MapView"))
const TablesView = lazy(() => import("@/features/networks/tables/TablesView"))

export function ResultsSection({ entity }: { entity: NetworkDescriptor }) {
  return (
    <BoardView
      projectId={entity.projectId}
      kind="network"
      scopeId={entity.path}
      renderAdjust={(figure, board) => (
        <AdjustPrompt
          title={figure.title}
          target={{
            surface: "board",
            board: board.scope_kind,
            scopeId: board.scope_id,
            boardName: board.name,
            entryId: figure.entry_id,
          }}
          onSend={(message) => requestChatMessage(entity.projectId, message)}
        />
      )}
      renderMapActions={(figure, payload) => <MapActions payload={payload} title={figure.title} />}
      renderExtra={(figure, payload) => (
        <AddToReportMenu
          projectId={entity.projectId}
          block={withCaption(payload.directive, figure.gist)}
        />
      )}
    />
  )
}

export function MapSection({ entity }: { entity: NetworkDescriptor }) {
  return <MapView projectId={entity.projectId} path={entity.path} />
}

export function TablesSection({ entity }: { entity: NetworkDescriptor }) {
  return <TablesView projectId={entity.projectId} path={entity.path} />
}
