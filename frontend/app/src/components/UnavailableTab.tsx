/**
 * A tab pointing at a resource that is gone (deleted elsewhere, stale deep
 * link, access revoked). Without this the tab sits on its loading spinner
 * forever.
 */
import { Unplug } from "lucide-react"
import { Button } from "@/components/ui/button"
import { closeDeletedTab, type TabDescriptor } from "@/stores/tabs"

export function UnavailableTab({
  title,
  message,
  desc,
}: {
  title: string
  message: string
  desc: TabDescriptor
}) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 p-8 text-center">
      <Unplug className="size-8 text-muted-foreground" />
      <div>
        <p className="font-medium">{title}</p>
        <p className="max-w-md text-sm text-muted-foreground">{message}</p>
      </div>
      <Button variant="outline" onClick={() => closeDeletedTab(desc)}>
        Close tab
      </Button>
    </div>
  )
}
