/**
 * Open on map pill action, loading the map dialog lazily so maplibre stays out of the chart chunk.
 */
import { lazy, Suspense, useState } from "react"
import { Map } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import type { InputPayload } from "@/features/charts"

const MapDialog = lazy(() => import("./MapDialog"))

export function OpenOnMap({ payload, title }: { payload: InputPayload; title: string }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <IconButton
        label="Open on map"
        variant="ghost"
        size="icon-sm"
        shape="pill"
        onClick={() => setOpen(true)}
      >
        <Map />
      </IconButton>
      {open && (
        <Suspense fallback={null}>
          <MapDialog open={open} onOpenChange={setOpen} payload={payload} title={title} />
        </Suspense>
      )}
    </>
  )
}
