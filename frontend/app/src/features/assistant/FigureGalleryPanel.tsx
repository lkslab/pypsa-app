/**
 * The figure gallery: one section per chart the assistant can produce, each
 * a strip of the same chart under different production inputs (many
 * categories, long names, missing values, a sankey cycle, a year of hourly
 * snapshots). Cards render exactly as in the chat, same theme and carrier
 * colours as the focused network gives a session, so the quirks shown are
 * the quirks a study would show. An input the figure template refused is
 * shown as the refusal text the analyst would have read. A render failure
 * stays on the card instead of being posted anywhere: this is what the
 * failure looks like, not a session's bug.
 */
import { useCallback, useMemo, useState } from "react"
import { Badge } from "@/components/ui/badge"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Spinner } from "@/components/ui/spinner"
import { ErrorState } from "@/components/list-rows"
import type { FigureSpec, FigureStyle } from "@/components/chart"
import type { AgentGalleryRow, AgentGalleryVariant } from "@/lib/api/client"
import { useFigureGallery } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { useParams } from "react-router"
import { useFocusedNetworkPath } from "@/stores/tabs"
import { FigureCardView } from "./FigureCardView"

type GalleryRow = AgentGalleryRow
type GalleryVariant = AgentGalleryVariant

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <div className="px-3 pt-3 pb-1 text-xs font-medium text-muted-foreground">{children}</div>
}

/** The template refused this variant's input: the text the analyst gets back instead of a chart. */
function RefusalCard({ name, error }: { name: string; error: string }) {
  return (
    <Card size="sm" className="w-full">
      <CardHeader>
        <CardTitle>{name}</CardTitle>
      </CardHeader>
      <CardContent>
        <div className="flex h-60 items-center justify-center px-6 text-center">
          <p className="text-xs text-destructive" data-testid="gallery-refusal">
            {error}
          </p>
        </div>
      </CardContent>
    </Card>
  )
}

function GalleryCard({ rowName, variant, figureStyle }: { rowName: string; variant: GalleryVariant; figureStyle: FigureStyle }) {
  const [failure, setFailure] = useState<string | null>(null)
  const onRenderFailure = useCallback((error: string) => setFailure(error), [])
  // The route types the spec as a loose record (a passthrough of what the
  // builder wrote, validated server-side), the same cast `useFigureSpec` makes.
  return (
    <div className="flex w-180 shrink-0 flex-col gap-1.5" data-testid="gallery-card">
      <div className="flex items-center gap-2 text-xs font-medium">
        {variant.label}
        {!variant.validated && <Badge variant="outline">not validated</Badge>}
        {variant.spec == null && <Badge variant="outline">refused</Badge>}
      </div>
      {variant.spec == null ? (
        <RefusalCard name={rowName} error={variant.error ?? "The template refused this input."} />
      ) : (
        <FigureCardView
          name={rowName}
          caption={variant.label}
          spec={variant.spec as unknown as FigureSpec}
          figureStyle={figureStyle}
          onRenderFailure={onRenderFailure}
        />
      )}
      <p className="text-xs text-muted-foreground">{variant.quirk}</p>
      {failure && (
        <p className="text-xs text-destructive" data-testid="gallery-failure">
          {failure}
        </p>
      )}
    </div>
  )
}

function GallerySection({ row, figureStyle }: { row: GalleryRow; figureStyle: FigureStyle }) {
  return (
    <section>
      <SectionTitle>
        {row.name} ({row.variants.length})
      </SectionTitle>
      <p className="px-3 pb-2 text-xs text-muted-foreground">{row.description}</p>
      <div className="flex gap-3 overflow-x-auto px-3 pb-3">
        {row.variants.map((variant) => (
          <GalleryCard key={variant.label} rowName={row.name} variant={variant} figureStyle={figureStyle} />
        ))}
      </div>
    </section>
  )
}

export function FigureGalleryPanel() {
  const { data: rows, isLoading, error, refetch } = useFigureGallery()
  const { projectId } = useParams()
  const networkPath = useFocusedNetworkPath()
  const { colorFor, nameFor } = useCarrierColors(projectId, networkPath)
  const style = useMemo(() => ({ colorFor, nameFor }), [colorFor, nameFor])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto">
        {isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : error ? (
          <ErrorState error={error} onRetry={() => void refetch()} className="p-3" />
        ) : (
          <div className="flex flex-col">
            {(rows ?? []).map((row) => (
              <GallerySection key={row.name} row={row} figureStyle={style} />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
