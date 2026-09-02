import { lazy, Suspense } from "react"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { ErrorState } from "@/components/list-rows"
import { useNetwork } from "@/lib/api/queries"
import { useTabEntry } from "@/stores/tab-context"
import { closeDeletedTab, networkIdOf } from "@/stores/tabs"

const TablesView = lazy(() => import("@/features/tables/TablesView"))

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function WorkspacePage() {
  const { entry } = useTabEntry()
  const id = networkIdOf(entry.desc)
  const { error, refetch } = useNetwork(id)

  if (!id) return null
  if (error) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
        <div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => closeDeletedTab({ kind: "network", networkId: id })}
          >
            Close tab
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0">
      <div className="min-w-0 flex-1">
        <Suspense fallback={<Spinner />}>
          <TablesView networkId={id} />
        </Suspense>
      </div>
    </div>
  )
}
