import { lazy, Suspense } from "react"
import { Unplug } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useNetwork } from "@/lib/api/queries"
import { useTabEntry } from "@/stores/tab-context"
import { closeDeletedTab, networkIdOf } from "@/stores/tabs"

const TablesView = lazy(() => import("@/features/tables/TablesView"))

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function WorkspacePage() {
  const { entry } = useTabEntry()
  const id = networkIdOf(entry.desc)
  const { error } = useNetwork(id)

  if (!id) return null
  if (error) {
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <Unplug />
          </EmptyMedia>
          <EmptyTitle>This network is unavailable</EmptyTitle>
          <EmptyDescription>
            {error instanceof Error ? error.message : String(error)}
          </EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button
            variant="outline"
            onClick={() => closeDeletedTab({ kind: "network", networkId: id })}
          >
            Close tab
          </Button>
        </EmptyContent>
      </Empty>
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
